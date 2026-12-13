import functools
import json
import tempfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import cast

from tests.support.documents import blank_png, garbage_pdf, scanned_pdf, scanned_png, text_pdf, truncated_pdf
from tests.support.gmailfake import Attachment, Mail, Recorded, serve
from tests.support.medhome import MESSAGES, TODAY, build_home, last_json, ledger, medbot, ok

EOB_LINES = [
    "Explanation of Benefits",
    "Provider: Bright Smile Dental",
    "Date of service: 2026-09-02",
    "Patient responsibility: $180.00",
]
SUBJECT = "Your Explanation of Benefits from Bright Smile Dental"


def eob_mail(attachments: tuple[Attachment, ...]) -> Mail:
    return Mail(
        id="m1",
        day="2026-09-20",
        sender="Insurer <eob@insurer.example.com>",
        subject=SUBJECT,
        body="Your Explanation of Benefits is attached.\n",
        attachments=attachments,
    )


def home_without_plain_eob(tmp_path: Path, name: str) -> Path:
    home = build_home(tmp_path / name)
    kept = [message for message in MESSAGES if message["id"] != "m1"]
    (home / "mail" / "messages.jsonl").write_text("".join(json.dumps(m) + "\n" for m in kept), encoding="utf-8")
    (home / "secrets").mkdir()
    (home / "secrets" / "gmail_token").write_text("synthetic-token\n", encoding="utf-8")
    return home


def drafts(home: Path) -> list[tuple[str, str, float]]:
    pending = cast(list[dict[str, object]], last_json(home, "pending", "--json")["pending"])
    return sorted(
        (str(item["provider"]), str(item["date_of_service"]), float(cast(float, item["amount"]))) for item in pending
    )


def plain_text_drafts(tmp_path: Path) -> list[tuple[str, str, float]]:
    return list(cached_plain_text_drafts())


@functools.cache
def cached_plain_text_drafts() -> tuple[tuple[str, str, float], ...]:
    home = build_home(Path(tempfile.mkdtemp()) / "plain")
    ok(home, "run", "--today", TODAY)
    return tuple(drafts(home))


def drafts_from_attachment(tmp_path: Path, name: str, attachment: Attachment) -> list[tuple[str, str, float]]:
    home = home_without_plain_eob(tmp_path, name)
    with serve(Recorded({"m1": eob_mail((attachment,))})) as base_url:
        ok(home, "gmail-sync", "--base-url", base_url)
    ok(home, "run", "--today", TODAY)
    return drafts(home)


def test_fr24_a_text_layer_pdf_eob_reads_like_the_plain_text_eob(tmp_path: Path) -> None:
    expected = plain_text_drafts(tmp_path)
    attachment = Attachment("eob.pdf", "application/pdf", text_pdf(EOB_LINES))
    assert expected and drafts_from_attachment(tmp_path, "pdf", attachment) == expected


def test_fr24_a_scanned_eob_reads_through_ocr_like_the_plain_text_eob(tmp_path: Path) -> None:
    expected = plain_text_drafts(tmp_path)
    scans = {
        "scan.pdf": Attachment("scan.pdf", "application/pdf", scanned_pdf(EOB_LINES)),
        "scan.png": Attachment("scan.png", "image/png", scanned_png(EOB_LINES)),
    }
    found = {name: drafts_from_attachment(tmp_path, name, attachment) for name, attachment in scans.items()}
    assert expected and found == {name: expected for name in scans}


UNREADABLE: dict[str, Callable[[], Attachment]] = {
    "truncated.pdf": lambda: Attachment("truncated.pdf", "application/pdf", truncated_pdf(EOB_LINES)),
    "garbage.pdf": lambda: Attachment("garbage.pdf", "application/pdf", garbage_pdf()),
    "empty.pdf": lambda: Attachment("empty.pdf", "application/pdf", b""),
    "blank.png": lambda: Attachment("blank.png", "image/png", blank_png()),
}


def outcome_for(tmp_path: Path, name: str, attachment: Attachment) -> tuple[list[str], list[str]]:
    home = home_without_plain_eob(tmp_path, name.replace(".", "-"))
    with serve(Recorded({"m1": eob_mail((attachment,))})) as base_url:
        ok(home, "gmail-sync", "--base-url", base_url)
    ok(home, "run", "--today", TODAY)
    rows = ledger(home)
    charge = next(str(row["charge_id"]) for row in rows if row.get("source_txn_id") == "t1")
    reasons = [str(row["reason"]) for row in rows if row.get("charge_id") == charge and row["event"] == "needs_user"]
    drafted = [
        str(row["draft_id"])
        for row in rows
        if row["event"] == "drafted" and charge in cast(list[str], row["charge_ids"])
    ]
    return reasons, drafted


def test_fr24_an_unreadable_attachment_makes_the_charge_needs_user_never_a_guessed_amount(tmp_path: Path) -> None:
    found = {name: outcome_for(tmp_path, name, make()) for name, make in UNREADABLE.items()}
    assert found == {name: ([f"unreadable attachment {name}"], []) for name in UNREADABLE}


def synced_twice(tmp_path: Path, mails: dict[str, Mail]) -> tuple[Path, Recorded]:
    home = home_without_plain_eob(tmp_path, "sync")
    recorded = Recorded(mails)
    with serve(recorded) as base_url:
        ok(home, "gmail-sync", "--base-url", base_url)
        ok(home, "gmail-sync", "--base-url", base_url)
    return home, recorded


TWO_MESSAGES = {
    "m1": eob_mail(
        (
            Attachment("eob.pdf", "application/pdf", text_pdf(EOB_LINES)),
            Attachment("scan.png", "image/png", scanned_png(EOB_LINES)),
        )
    ),
    "m9": Mail("m9", "2026-10-02", "Clinic <billing@clinic.example.com>", "Statement", "Attached.\n", ()),
}


def test_fr24_gmail_sync_fetches_each_attachment_once_per_message_id(tmp_path: Path) -> None:
    _, recorded = synced_twice(tmp_path, TWO_MESSAGES)
    fetched = Counter(path for _, path in recorded.requests if "/attachments/" in path)
    expected = {f"/gmail/v1/users/me/messages/m1/attachments/m1-a{index}": 1 for index in range(2)}
    assert dict(fetched) == expected


def test_fr24_gmail_sync_keeps_each_attachments_bytes_in_the_data_home(tmp_path: Path) -> None:
    home, _ = synced_twice(tmp_path, TWO_MESSAGES)
    stored = {path.name: path.read_bytes() for path in (home / "mail").rglob("*") if path.suffix in (".pdf", ".png")}
    assert stored == {a.name: a.data for a in TWO_MESSAGES["m1"].attachments}


def test_fr24_gmail_sync_only_reads_from_gmail(tmp_path: Path) -> None:
    _, recorded = synced_twice(tmp_path, TWO_MESSAGES)
    assert recorded.requests and {method for method, _ in recorded.requests} == {"GET"}


SPACELESS_LINES = [
    "EXPLANATIONOFBENEFITS",
    "Provider:BrightSmileDental",
    "Dateofservice:2026-09-02",
    "Patientresponsibility:$180.00",
]


def test_fr24_an_eob_whose_ocr_dropped_the_spaces_reads_like_the_plain_text_eob(tmp_path: Path) -> None:
    expected = plain_text_drafts(tmp_path)
    attachment = Attachment("ocr.pdf", "application/pdf", text_pdf(SPACELESS_LINES))
    assert expected and drafts_from_attachment(tmp_path, "spaceless", attachment) == expected


SPLIT_PROVIDER_LAYOUTS = {
    "label-alone": ["Provider:", "Bright Smile Dental"],
    "name-wrapped": ["Provider: Bright Smile", "Dental", "1200 Pine St Seattle WA"],
    "label-alone-name-wrapped": ["PROVIDER:", "Bright Smile", "Dental"],
}


def split_provider_lines(provider_lines: list[str]) -> list[str]:
    return [
        "Explanation of Benefits",
        *provider_lines,
        "Date of service: 2026-09-02",
        "Patient responsibility: $180.00",
    ]


def test_fr24_an_eob_whose_ocr_split_the_provider_line_reads_like_the_plain_text_eob(tmp_path: Path) -> None:
    expected = plain_text_drafts(tmp_path)
    found = {
        name: drafts_from_attachment(
            tmp_path, name, Attachment(f"{name}.pdf", "application/pdf", text_pdf(split_provider_lines(lines)))
        )
        for name, lines in SPLIT_PROVIDER_LAYOUTS.items()
    }
    assert expected and found == {name: expected for name in SPLIT_PROVIDER_LAYOUTS}


def test_fr24_an_attachment_path_outside_the_mail_folder_is_never_read(tmp_path: Path) -> None:
    home = home_without_plain_eob(tmp_path, "escape")
    outside = tmp_path / "outside" / "eob.pdf"
    outside.parent.mkdir()
    outside.write_bytes(text_pdf(EOB_LINES))
    (home / "secrets" / "eob.pdf").write_bytes(text_pdf(EOB_LINES))
    paths = {"relative": "../../outside/eob.pdf", "absolute": str(outside), "secrets": "../secrets/eob.pdf"}
    messages = [
        {
            **MESSAGES[0],
            "id": f"x-{label}",
            "body": "Attached.\n",
            "attachments": [{"name": "eob.pdf", "mime_type": "application/pdf", "path": path}],
        }
        for label, path in paths.items()
    ]
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(m) + "\n" for m in messages))
    result = medbot(home, "run", "--today", TODAY)
    assert result.returncode == 1 and result.stderr.startswith("medbot: ") and "Traceback" not in result.stderr
    assert not [log for log in (home / "runs").rglob("sandbox.jsonl") if log.read_text(encoding="utf-8").strip()]
    assert drafts(home) == []


def home_with_hand_added_mail(tmp_path: Path, name: str, entries: list[object], subject: str) -> Path:
    home = home_without_plain_eob(tmp_path, name)
    (home / "mail" / "attachments" / "a0").mkdir(parents=True)
    (home / "mail" / "attachments" / "a0" / "eob.pdf").write_bytes(text_pdf(EOB_LINES))
    (home / "mail" / "eob.pdf").write_bytes(text_pdf(EOB_LINES))
    message = {**MESSAGES[0], "subject": subject, "body": "Attached.\n", "attachments": entries}
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(message) + "\n")
    return home


HAND_ADDED_ENTRIES: dict[str, object] = {
    "plain-name": "eob.pdf",
    "plain-mail-relative": "attachments/a0/eob.pdf",
    "plain-home-relative": "mail/attachments/a0/eob.pdf",
    "object-home-relative": {"name": "eob.pdf", "path": "mail/attachments/a0/eob.pdf"},
    "object-path-only": {"path": "attachments/a0/eob.pdf"},
}


def test_fr24_a_hand_added_attachment_entry_reads_whether_a_plain_path_or_relative_to_the_data_home(
    tmp_path: Path,
) -> None:
    expected = plain_text_drafts(tmp_path)
    found: dict[str, list[tuple[str, str, float]]] = {}
    for label, entry in HAND_ADDED_ENTRIES.items():
        home = home_with_hand_added_mail(tmp_path, label, [entry], "Statement")
        ok(home, "run", "--today", TODAY)
        found[label] = drafts(home)
    assert expected and found == {label: expected for label in HAND_ADDED_ENTRIES}


def test_fr24_an_attachment_whose_file_resolves_nowhere_is_never_silently_dropped(tmp_path: Path) -> None:
    tied = home_with_hand_added_mail(tmp_path, "tied", ["attachments/gone/eob.pdf"], SUBJECT)
    ok(tied, "run", "--today", TODAY)
    charge = next(str(row["charge_id"]) for row in ledger(tied) if row.get("source_txn_id") == "t1")
    reasons = [str(row["reason"]) for row in ledger(tied) if row.get("charge_id") == charge and "reason" in row]
    assert reasons == ["unreadable attachment eob.pdf"]
    untied = home_with_hand_added_mail(tmp_path, "untied", ["attachments/gone/eob.pdf"], "Statement")
    result = medbot(untied, "run", "--today", TODAY)
    assert result.returncode == 1
    assert result.stderr.startswith("medbot: ") and "Traceback" not in result.stderr
    assert "attachments/gone/eob.pdf" in result.stderr and "m1" in result.stderr


MALFORMED_MAIL_LINES = {
    "not-json": "{not json\n",
    "no-id": json.dumps({"date": "2026-09-20", "body": "Attached.\n"}) + "\n",
    "entry-not-a-path": json.dumps({**MESSAGES[0], "id": "m8", "attachments": [7]}) + "\n",
    "attachments-not-a-list": json.dumps({**MESSAGES[0], "id": "m8", "attachments": "eob.pdf"}) + "\n",
}


def test_fr24_a_malformed_mail_line_stops_run_with_a_medbot_error_never_a_traceback(tmp_path: Path) -> None:
    nulled = home_with_hand_added_mail(tmp_path, "nulled", [], "Statement")
    with (nulled / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({**MESSAGES[1], "attachments": None}) + "\n")
    ok(nulled, "run", "--today", TODAY)
    found: dict[str, tuple[int, bool]] = {}
    for label, line in MALFORMED_MAIL_LINES.items():
        home = home_without_plain_eob(tmp_path, label)
        with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line)
        result = medbot(home, "run", "--today", TODAY)
        clean = result.stderr.startswith("medbot: ") and "messages.jsonl" in result.stderr
        found[label] = (result.returncode, clean and "Traceback" not in result.stderr)
    assert found == {label: (1, True) for label in MALFORMED_MAIL_LINES}
