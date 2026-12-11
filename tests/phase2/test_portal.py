import json
from pathlib import Path

import pytest
from medbot.cli import app
from typer.testing import CliRunner

RUNNER = CliRunner()
NOTICE = "Confidentiality Notice: for the intended recipients."
RELAY = "no-reply_at_kareo_com_ab12cd34_x9yz" + "@" + "icloud.com"


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def tebra(path: Path) -> Path:
    inbox = [
        {"id": "m-1", "from": "Clinic A", "subject": "Reminder", "body": "Due.", "at": "2026-12-01T10:00"},
        {"id": "m-2", "from": "Clinic A", "subject": "Closed", "body": "Closed.", "at": "2026-12-05T09:00"},
    ]
    path.write_text(json.dumps({"portal": "tebra", "inbox": inbox, "sent": []}) + "\n", encoding="utf-8")
    return path


def lines(output: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def test_sync_stores_each_message_once(tmp_path: Path) -> None:
    recorded = tebra(tmp_path / "tebra.json")
    store = tmp_path / "inbox.jsonl"
    trace = tmp_path / "traces.jsonl"
    args = ["portal", "sync", "tebra", "--recorded", str(recorded), "--store", str(store), "--trace", str(trace)]
    first = RUNNER.invoke(app, args)
    second = RUNNER.invoke(app, args)
    assert first.exit_code == 0 and second.exit_code == 0
    assert len(store.read_text(encoding="utf-8").splitlines()) == 2
    assert [(row["message_id"], row["result"]) for row in lines(trace.read_text(encoding="utf-8"))] == [
        ("m-1", "Applied"),
        ("m-2", "Applied"),
        ("m-1", "AlreadyApplied"),
        ("m-2", "AlreadyApplied"),
    ]
    assert [row["result"] for row in lines(second.output)] == ["AlreadyApplied", "AlreadyApplied"]


def draft_row() -> dict[str, object]:
    return {
        "id": "d1",
        "kind": "book",
        "portal": "tebra",
        "provider": "Clinic A",
        "service": "dental cleaning",
        "at": "2026-12-18T09:00",
        "text": "Please book.",
    }


def test_approve_sends_once(tmp_path: Path) -> None:
    recorded = tebra(tmp_path / "tebra.json")
    outbox = write_jsonl(tmp_path / "outbox.jsonl", [draft_row()])
    trace = tmp_path / "traces.jsonl"
    args = ["portal", "approve", "d1", "--outbox", str(outbox), "--recorded", str(recorded), "--trace", str(trace)]
    first = RUNNER.invoke(app, args)
    second = RUNNER.invoke(app, args)
    sent = RUNNER.invoke(app, ["portal", "sent", "tebra", "--recorded", str(recorded)])
    assert lines(first.output)[0]["result"] == "Applied"
    assert lines(second.output)[0]["result"] == "AlreadyApplied"
    assert len(lines(sent.output)) == 1
    written = lines(trace.read_text(encoding="utf-8"))
    assert [row["result"] for row in written] == ["Applied", "AlreadyApplied"]
    assert written[0]["id"] == written[1]["id"] and written[0]["draft_id"] == "d1"


def test_approve_unknown_draft_fails(tmp_path: Path) -> None:
    recorded = tebra(tmp_path / "tebra.json")
    outbox = write_jsonl(tmp_path / "outbox.jsonl", [draft_row()])
    args = ["portal", "approve", "nope", "--outbox", str(outbox), "--recorded", str(recorded)]
    assert RUNNER.invoke(app, args).exit_code != 0


def home(tmp_path: Path, session: bool) -> dict[str, str]:
    root = tmp_path / "home"
    (root / "secrets" / "portals").mkdir(parents=True)
    (root / "profile.toml").write_text("", encoding="utf-8")
    if session:
        (root / "secrets" / "portals" / "tebra.json").write_text('{"cookie": "CANARY"}', encoding="utf-8")
    return {"MEDBOT_HOME": str(root)}


def test_sync_without_session_needs_david(tmp_path: Path) -> None:
    result = RUNNER.invoke(app, ["portal", "sync", "tebra"], env=home(tmp_path, False))
    assert "NEEDS DAVID: tebra login" in str(result.exception)


def test_live_sync_fails_without_leaking_session(tmp_path: Path) -> None:
    store = tmp_path / "inbox.jsonl"
    trace = tmp_path / "traces.jsonl"
    args = ["portal", "sync", "tebra", "--store", str(store), "--trace", str(trace)]
    result = RUNNER.invoke(app, args, env=home(tmp_path, True))
    assert result.exit_code == 0
    assert lines(result.output)[0]["result"] == "Failed"
    assert "CANARY" not in result.output
    assert not store.exists() and not trace.exists()


def mail(row_id: str, sender: str, subject: str, body: str) -> dict[str, object]:
    return {"id": row_id, "date": "2026-07-15", "from": sender, "subject": subject, "body": body}


@pytest.mark.parametrize(
    ("sender", "subject", "body", "expected"),
    [
        (RELAY, "New message from Pat Example", f"null\n\n{NOTICE}", 1),
        ("noreply@tebra.com", "New message from Pat Example", "null", 1),
        ("noreply@tebra.com", "New message from Pat Example", "Hello, your results are in.", 0),
        ("noreply@example.com", "New message from Pat Example", "null", 0),
        ("noreply@kareo.com", "Statement ready", "null", 0),
    ],
)
def test_pending_lists_contentless_notifications(
    tmp_path: Path, sender: str, subject: str, body: str, expected: int
) -> None:
    path = write_jsonl(tmp_path / "mail.jsonl", [mail("t1", sender, subject, body)])
    result = RUNNER.invoke(app, ["portal", "pending", "--mail", str(path)])
    rows = lines(result.output)
    assert len(rows) == expected
    if rows:
        assert rows[0] == {
            "portal": "tebra",
            "provider": "Pat Example",
            "message_id": "t1",
            "date": "2026-07-15",
            "body": None,
        }


@pytest.mark.parametrize(
    ("subject", "when", "at", "status"),
    [
        (
            "Confirmation Required: Sam's December 11, 2026 appointment at Example Clinic Fremont",
            "Friday, December 11, 2026 at 9:20 am PST",
            "2026-12-11T09:20:00-08:00",
            "confirmation_required",
        ),
        (
            "Appointment Reminder: Sam's July 1, 2026 appointment at Example Clinic Fremont",
            "Wednesday, July 1, 2026 at 9:20 am PDT",
            "2026-07-01T09:20:00-07:00",
            "scheduled",
        ),
    ],
)
def test_appointments_from_athena_mail(tmp_path: Path, subject: str, when: str, at: str, status: str) -> None:
    body = f"| # Sam |\n| {when} |\n| Example Clinic Fremont |"
    path = write_jsonl(tmp_path / "mail.jsonl", [mail("a1", "noreply@patient-message.com", subject, body)])
    result = RUNNER.invoke(app, ["appointments", "--mail", str(path)])
    assert lines(result.output) == [
        {"provider": "Example Clinic Fremont", "at": at, "portal": "athenahealth", "status": status, "source": "a1"}
    ]


def test_appointments_ignore_other_senders(tmp_path: Path) -> None:
    subject = "Confirmation Required: Sam's appointment at Example Clinic Fremont"
    body = "Friday, December 11, 2026 at 9:20 am PST"
    path = write_jsonl(tmp_path / "mail.jsonl", [mail("a1", "noreply@example.com", subject, body)])
    assert lines(RUNNER.invoke(app, ["appointments", "--mail", str(path)]).output) == []
