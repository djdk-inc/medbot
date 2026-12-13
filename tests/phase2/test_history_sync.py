import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from tests.support.medcli import Ran, empty_sheet, event, medbot, sheet_tabs, snapshot, write_json, write_jsonl

TODAY = "2026-12-12"
BRIGHT = "Bright Smile Dental"
ELM = "Elm Street Primary Care"


def mail(mail_id: str, day: str, subject: str, body: str) -> dict[str, str]:
    return {"id": mail_id, "date": day, "from": "notices@example-health.test", "subject": subject, "body": body}


def eob(mail_id: str, provider: str, day: str, service: str) -> dict[str, str]:
    body = f"Provider: {provider}\nDate of service: {day}\nService: {service}\nPatient responsibility: $40.00\n"
    return mail(mail_id, day, "Your Explanation of Benefits is ready", body)


def visit(mail_id: str, provider: str, day: str, kind: str) -> dict[str, str]:
    return mail(mail_id, day, "Your visit summary", f"Provider: {provider}\nDate: {day}\nType: {kind}\n")


def record(file_id: str, provider: str, day: str, kind: str) -> dict[str, str]:
    return {"id": file_id, "name": f"{file_id}.txt", "text": f"Provider: {provider}\nDate: {day}\nType: {kind}\n"}


@dataclass(frozen=True)
class Sources:
    calendar: Path
    mail: Path
    drive: Path
    sheet: Path
    trace: Path


def sources(
    root: Path,
    events: list[dict[str, Any]],
    mails: list[dict[str, str]],
    files: list[dict[str, str]],
) -> Sources:
    root.mkdir(parents=True, exist_ok=True)
    return Sources(
        calendar=write_json(root / "cal.json", {"events": events}),
        mail=write_jsonl(root / "messages.jsonl", mails),
        drive=write_json(root / "drive.json", {"files": files}),
        sheet=empty_sheet(root / "sheet.json"),
        trace=root / "traces.jsonl",
    )


def sync(s: Sources) -> Ran:
    return medbot(
        "history",
        "sync",
        "--today",
        TODAY,
        "--calendar",
        s.calendar,
        "--mail",
        s.mail,
        "--drive",
        s.drive,
        "--sheet",
        s.sheet,
        "--trace",
        s.trace,
    )


def written(s: Sources) -> dict[str, list[tuple[str, str, str]]]:
    tabs = sheet_tabs(s.sheet)
    return {
        tab: sorted((row[1], row[3], " ".join(row[2].lower().split())) for row in rows) for tab, rows in tabs.items()
    }


DISTINCT = {
    "events": [
        event("c1", f"Dental cleaning — {BRIGHT}", "2026-06-03T09:00", "2026-06-03T10:00"),
        event("c2", "Team lunch", "2026-06-04T12:00", "2026-06-04T13:00"),
        event("c3", f"Physical — {ELM}", "2026-12-20T09:00", "2026-12-20T10:00"),
    ],
    "mails": [
        eob("m1", ELM, "2026-03-10", "Physical exam"),
        visit("m2", ELM, "2026-10-01", "Vaccine (influenza)"),
        mail("m3", "2026-10-02", "Your order has shipped", "Tracking number 1Z999"),
    ],
    "files": [record("d1", ELM, "2026-10-01", "Prescription")],
}
EXPECTED = {
    "dental records": [("dental", "2026-06-03", "bright smile dental")],
    "physicals": [("physical", "2026-03-10", "elm street primary care")],
    "vaccines": [("vaccine", "2026-10-01", "elm street primary care")],
    "prescriptions": [("prescription", "2026-10-01", "elm street primary care")],
}


def test_fr34_sync_writes_each_new_record_from_every_source_once_to_its_tab(tmp_path: Path) -> None:
    s = sources(tmp_path, DISTINCT["events"], DISTINCT["mails"], DISTINCT["files"])
    ran = sync(s)
    assert ran.code == 0, ran.stderr
    assert written(s) == EXPECTED
    assert sorted(str(row["tab"]) for row in ran.rows if row.get("result") == "Applied") == sorted(EXPECTED)


DUPLICATED = {
    "events": [event("c1", f"Dental cleaning — {BRIGHT}", "2026-06-03T09:00", "2026-06-03T10:00")],
    "mails": [
        eob("m1", "BRIGHT SMILE  DENTAL", "2026-06-03", "Dental cleaning"),
        eob("m2", ELM, "2026-03-10", "Physical exam"),
        visit("m3", ELM, "2026-03-10", "Physical"),
    ],
    "files": [
        record("d1", BRIGHT, "2026-06-03", "Dental exam"),
        record("d2", "elm street primary care", "2026-03-10", "Physical"),
        record("d3", BRIGHT, "2026-06-04", "Dental x-rays"),
    ],
}


def test_fr34_a_record_seen_in_several_sources_is_written_once(tmp_path: Path) -> None:
    s = sources(tmp_path, DUPLICATED["events"], DUPLICATED["mails"], DUPLICATED["files"])
    ran = sync(s)
    assert ran.code == 0, ran.stderr
    assert written(s) == {
        "dental records": [
            ("dental", "2026-06-03", "bright smile dental"),
            ("dental", "2026-06-04", "bright smile dental"),
        ],
        "physicals": [("physical", "2026-03-10", "elm street primary care")],
        "vaccines": [],
        "prescriptions": [],
    }


def test_fr34_a_rerun_adds_nothing(tmp_path: Path) -> None:
    s = sources(tmp_path, DUPLICATED["events"], DUPLICATED["mails"], DISTINCT["files"])
    assert sync(s).code == 0
    before = snapshot(s.sheet)
    ran = sync(s)
    assert ran.code == 0, ran.stderr
    assert [row for row in ran.rows if row.get("result") == "Applied"] == []
    assert snapshot(s.sheet) == before


def containers(node: object) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        mapping = cast(dict[str, object], node)
        found: list[dict[str, Any]] = []
        for key, value in mapping.items():
            if key == "containers" and isinstance(value, list):
                found += [cast(dict[str, Any], item) for item in cast(list[object], value) if isinstance(item, dict)]
            else:
                found += containers(value)
        return found
    if isinstance(node, list):
        return [item for value in cast(list[object], node) for item in containers(value)]
    return []


def test_fr34_the_sync_runs_as_a_scheduled_cloud_run_job_in_djdk_inc(tmp_path: Path) -> None:
    out = tmp_path / "deploy"
    ran = medbot("history", "schedule", "--out", out)
    assert ran.code == 0, ran.stderr
    job = json.loads((out / "job.json").read_text(encoding="utf-8"))
    scheduler = json.loads((out / "scheduler.json").read_text(encoding="utf-8"))
    assert job["kind"] == "Job" and job["apiVersion"].startswith("run.googleapis.com/")
    name = job["metadata"]["name"]
    region = job["metadata"]["labels"]["cloud.googleapis.com/location"]
    [container] = containers(job)
    args = [str(arg) for arg in container["args"]]
    assert args[:2] == ["history", "sync"]
    assert medbot(*args, "--help").code == 0
    target = scheduler["httpTarget"]
    assert target["uri"] == f"https://run.googleapis.com/v2/projects/djdk-inc/locations/{region}/jobs/{name}:run"
    assert target["httpMethod"] == "POST"
    assert target["oauthToken"]["serviceAccountEmail"].endswith("@djdk-inc.iam.gserviceaccount.com")
    assert len(scheduler["schedule"].split()) == 5
    assert sorted(path.name for path in out.iterdir()) == ["job.json", "scheduler.json"]


def test_fr34_a_visit_already_marked_done_is_not_written_again(tmp_path: Path) -> None:
    s = sources(tmp_path, DUPLICATED["events"], [], [])
    cadences = write_jsonl(
        tmp_path / "cadences.jsonl", [{"service": "dental cleaning", "interval_months": 6, "last_done": "2025-01-01"}]
    )
    marked = medbot(
        "visit",
        "sync",
        "--today",
        TODAY,
        "--cadences",
        cadences,
        "--calendar",
        s.calendar,
        "--sheet",
        s.sheet,
        "--trace",
        s.trace,
    )
    assert marked.code == 0, marked.stderr
    assert sync(s).code == 0
    assert written(s)["dental records"] == [("dental", "2026-06-03", "bright smile dental")]


SYNONYMS = {
    "events": [
        event("c1", f"Annual physical — {ELM}", "2026-02-03T09:00", "2026-02-03T10:00"),
        event("c2", f"Teeth cleaning — {BRIGHT}", "2026-05-05T09:00", "2026-05-05T10:00"),
    ],
    "mails": [
        visit("m1", ELM, "2026-09-09", "Flu shot"),
        eob("m2", ELM, "2026-09-20", "COVID booster"),
        mail(
            "m3",
            "2026-08-01",
            "Your Explanation of Benefits is ready",
            f"Provider: {ELM}\nDate of service: 07/14/2026\nService: Tdap vaccine\n",
        ),
    ],
    "files": [record("d1", ELM, "2026-10-10", "Rx refill")],
}


def test_fr34_records_named_in_common_words_or_us_dates_are_kept(tmp_path: Path) -> None:
    s = sources(tmp_path, SYNONYMS["events"], SYNONYMS["mails"], SYNONYMS["files"])
    ran = sync(s)
    assert ran.code == 0, ran.stderr
    elm = "elm street primary care"
    assert written(s) == {
        "physicals": [("physical", "2026-02-03", elm)],
        "dental records": [("dental", "2026-05-05", "bright smile dental")],
        "vaccines": [("vaccine", "2026-07-14", elm), ("vaccine", "2026-09-09", elm), ("vaccine", "2026-09-20", elm)],
        "prescriptions": [("prescription", "2026-10-10", elm)],
    }


def test_fr34_a_record_dated_after_today_is_not_written(tmp_path: Path) -> None:
    s = sources(
        tmp_path,
        [],
        [visit("m1", ELM, "2027-02-02", "Physical"), eob("m2", BRIGHT, "2026-12-13", "Dental cleaning")],
        [record("d1", ELM, "2026-12-31", "Prescription")],
    )
    ran = sync(s)
    assert ran.code == 0, ran.stderr
    assert all(rows == [] for rows in written(s).values())
