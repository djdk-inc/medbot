import json
import re
import string
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

from medbot import mailbox
from medbot.effects import append_jsonl, effect_id, emit
from medbot.gcalendar import Calendar, LiveCalendar, RecordedCalendar
from medbot.history import KIND_WORDS, Record, failed, suggestion
from medbot.home import Home, MedbotError, access_token, config, home_root
from medbot.sheet import LiveSheet, RecordedSheet, SheetStore

DRIVE = "https://www.googleapis.com/drive/v3/files"
DOC = "application/vnd.google-apps.document"
PLAIN = "text/plain"
DATE_LINE = re.compile(r"^\s*(?:date of service|date)\s*:\s*(\d{4}-\d{2}-\d{2})\s*$", re.IGNORECASE | re.MULTILINE)
PROVIDER_LINE = re.compile(r"^\s*provider\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
TYPE_LINE = re.compile(r"^\s*(?:service|type)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class Seen:
    record: Record
    source: str


def normalize(provider: str) -> str:
    return " ".join(provider.lower().split())


def sync_record_id(record: Record) -> str:
    return effect_id("history", record.kind, normalize(record.name), record.date)


def parse_text(text: str) -> Record | None:
    provider = PROVIDER_LINE.search(text)
    day = DATE_LINE.search(text)
    label = TYPE_LINE.search(text)
    if provider is None or day is None or label is None:
        return None
    words = label.group(1).split()
    word = words[0].lower().strip(string.punctuation) if words else ""
    kind = KIND_WORDS.get(word)
    if kind is None:
        return None
    return Record(kind, provider.group(1), day.group(1))


def calendar_records(calendar: Calendar, today: date) -> list[Seen]:
    found = (suggestion(event, today) for event in calendar.events())
    return [Seen(Record(s.kind, s.provider, s.date), "calendar") for s in found if s is not None]


def mail_records(path: Path) -> list[Seen]:
    if not path.is_file():
        raise MedbotError(f"mail file {path} not found")
    parsed = (parse_text(item.body) for item in mailbox.load(path))
    return [Seen(record, "mail") for record in parsed if record is not None]


def drive_get(token: str, url: str) -> bytes:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return cast(bytes, response.read())


def live_drive_texts(token: str, folder: str) -> list[str]:
    texts: list[str] = []
    page = ""
    while True:
        params = {
            "q": f"'{folder}' in parents and trashed = false",
            "fields": "nextPageToken,files(id,name,mimeType)",
            **({"pageToken": page} if page else {}),
        }
        listing = cast(dict[str, Any], json.loads(drive_get(token, f"{DRIVE}?{urllib.parse.urlencode(params)}")))
        for item in cast(list[dict[str, Any]], listing.get("files", [])):
            file_id = urllib.parse.quote(str(item["id"]), safe="")
            mime = str(item.get("mimeType", ""))
            if mime == DOC:
                url = f"{DRIVE}/{file_id}/export?mimeType={urllib.parse.quote(PLAIN, safe='')}"
            elif mime == PLAIN:
                url = f"{DRIVE}/{file_id}?alt=media"
            else:
                continue
            texts.append(drive_get(token, url).decode("utf-8", errors="replace"))
        page = str(listing.get("nextPageToken", ""))
        if not page:
            return texts


def recorded_drive_texts(path: Path) -> list[str]:
    data = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    return [str(item.get("text", "")) for item in cast(list[dict[str, Any]], data.get("files", []))]


def drive_records(path: Path | None, token: str) -> list[Seen]:
    if path is not None:
        texts = recorded_drive_texts(path)
    else:
        folder = str(config().get("records_folder_id", ""))
        if not folder:
            raise MedbotError("records_folder_id is not set in config")
        texts = live_drive_texts(token, folder)
    parsed = (parse_text(text) for text in texts)
    return [Seen(record, "drive") for record in parsed if record is not None]


def blocked(name: str, error: Exception) -> dict[str, Any]:
    reason = str(error) if isinstance(error, MedbotError) else type(error).__name__
    return {"source": name, "blocked": reason}


def google_token() -> str:
    home = Home(home_root())
    return access_token(home, home.google_token, "Google")


def gather(
    today: date, calendar: Path | None, mail: Path | None, drive: Path | None
) -> tuple[list[Seen], list[dict[str, Any]]]:
    mail_path = mail if mail is not None else Home(home_root()).mail
    readers = {
        "calendar": lambda: calendar_records(
            RecordedCalendar(calendar) if calendar is not None else LiveCalendar(google_token()), today
        ),
        "mail": lambda: mail_records(mail_path),
        "drive": lambda: drive_records(drive, "" if drive is not None else google_token()),
    }
    seen: list[Seen] = []
    problems: list[dict[str, Any]] = []
    for name, read in readers.items():
        try:
            seen += read()
        except Exception as error:
            problems.append(blocked(name, error))
    return seen, problems


def distinct(seen: list[Seen]) -> dict[str, tuple[Record, list[str]]]:
    found: dict[str, tuple[Record, list[str]]] = {}
    for item in seen:
        key = sync_record_id(item.record)
        record, sources = found.get(key, (item.record, []))
        found[key] = (record, sources if item.source in sources else [*sources, item.source])
    return found


def open_store(sheet: Path | None) -> SheetStore:
    if sheet is not None:
        return RecordedSheet(sheet)
    return LiveSheet(google_token(), str(config().get("history_sheet_id", "")))


def run(
    today: date, calendar: Path | None, mail: Path | None, drive: Path | None, sheet: Path | None, trace: Path
) -> None:
    seen, problems = gather(today, calendar, mail, drive)
    for problem in problems:
        emit(problem)
    if not seen:
        return
    try:
        store = open_store(sheet)
    except Exception as error:
        emit(failed(error).payload())
        return
    cache: dict[str, set[str]] = {}
    for record_id, (record, sources) in distinct(seen).items():
        try:
            if record.tab not in cache:
                cache[record.tab] = {row[0] for row in store.rows(record.tab) if row}
            outcome = "AlreadyApplied" if record_id in cache[record.tab] else "Applied"
            if outcome == "Applied":
                store.append(record.tab, [record_id, record.kind, record.name, record.date])
                cache[record.tab].add(record_id)
        except Exception as error:
            emit(failed(error).payload())
            continue
        line = {
            "id": effect_id("history_row", record.tab, record_id),
            "kind": "history_row",
            "tab": record.tab,
            "record_id": record_id,
            "result": outcome,
        }
        append_jsonl(trace, [line])
        extra = {"tab": record.tab, "record_id": record_id, "sources": sources}
        emit({"result": outcome, **extra})
