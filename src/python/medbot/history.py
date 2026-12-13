from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import typer

from medbot.effects import Receipt, append_jsonl, effect_id, emit, read_jsonl
from medbot.gcalendar import Event, open_calendar
from medbot.home import MedbotError, parse_day
from medbot.sheet import SheetStore, open_sheet

TAB_FOR_KIND = {
    "vaccine": "vaccines",
    "prescription": "prescriptions",
    "dental": "dental records",
    "physical": "physicals",
}
KIND_WORDS = {
    "physical": "physical",
    "vaccine": "vaccine",
    "vaccination": "vaccine",
    "shot": "vaccine",
    "booster": "vaccine",
    "immunization": "vaccine",
    "tdap": "vaccine",
    "flu": "vaccine",
    "dental": "dental",
    "teeth": "dental",
    "prescription": "prescription",
    "rx": "prescription",
    "refill": "prescription",
}
FALLBACK_WORDS = {"cleaning": "dental"}


def kind_of(label: str) -> str | None:
    words = ["".join(ch for ch in word.lower() if ch.isalnum()) for word in label.split()]
    for table in (KIND_WORDS, FALLBACK_WORDS):
        found = next((table[word] for word in words if word in table), None)
        if found is not None:
            return found
    return None


ROW_KEYS = ("record_id", "kind", "name", "date")
DASH = " — "
Outcome = Literal["Applied", "AlreadyApplied"]


@dataclass(frozen=True)
class Record:
    kind: str
    name: str
    date: str

    @property
    def tab(self) -> str:
        return TAB_FOR_KIND[self.kind]

    @property
    def record_id(self) -> str:
        return effect_id("history", self.kind, self.name, self.date)

    @property
    def row(self) -> list[str]:
        return [self.record_id, self.kind, self.name, self.date]


@dataclass(frozen=True)
class Suggestion:
    kind: str
    date: str
    provider: str
    source: str


def parse_records(path: Path) -> list[Record]:
    return [Record(str(row["kind"]), str(row["name"]), str(row["date"])) for row in read_jsonl(path)]


def is_present(rows: list[list[str]], record: Record) -> bool:
    return any(row and row[0] == record.record_id for row in rows)


def suggestion(event: Event, today: date) -> Suggestion | None:
    label, separator, provider = event.summary.partition(DASH)
    kind = kind_of(label)
    if event.is_hold or event.status != "confirmed" or not separator or kind is None or event.day >= today:
        return None
    return Suggestion(kind, event.start[:10], provider.strip(), event.id)


def apply_record(store: SheetStore, record: Record) -> Outcome:
    if is_present(store.rows(record.tab), record):
        return "AlreadyApplied"
    store.append(record.tab, record.row)
    return "Applied"


def failed(error: Exception) -> Receipt:
    actual = str(error) if isinstance(error, MedbotError) else type(error).__name__
    return Receipt("Failed", expected="history row written", actual=actual)


def register(app: typer.Typer) -> None:
    group = typer.Typer(help="Medical history sheet.", no_args_is_help=True)

    @group.command("add")
    def add(
        file: Path,
        sheet: Annotated[Path | None, typer.Option()] = None,
        trace: Annotated[Path, typer.Option()] = Path("traces.jsonl"),
    ) -> None:
        store = open_sheet(sheet)
        for record in parse_records(file):
            try:
                outcome = apply_record(store, record)
            except Exception as error:
                emit(failed(error).payload())
                continue
            line = {
                "id": effect_id("history_row", record.tab, record.record_id),
                "kind": "history_row",
                "tab": record.tab,
                "record_id": record.record_id,
                "result": outcome,
            }
            append_jsonl(trace, [line])
            emit(Receipt(outcome, extra={"tab": record.tab, "record_id": record.record_id}).payload())

    @group.command("show")
    def show(
        tab: Annotated[str, typer.Option()],
        sheet: Annotated[Path | None, typer.Option()] = None,
    ) -> None:
        for row in open_sheet(sheet).rows(tab):
            emit(dict(zip(ROW_KEYS, row, strict=False)))

    @group.command("suggest")
    def suggest(
        today: Annotated[str, typer.Option()],
        calendar: Annotated[Path | None, typer.Option()] = None,
    ) -> None:
        as_of = parse_day(today, "--today")
        for event in open_calendar(calendar).events():
            found = suggestion(event, as_of)
            if found is not None:
                emit({"kind": found.kind, "date": found.date, "provider": found.provider, "source": found.source})

    @group.command("sync")
    def sync(
        today: Annotated[str | None, typer.Option()] = None,
        calendar: Annotated[Path | None, typer.Option()] = None,
        mail: Annotated[Path | None, typer.Option()] = None,
        drive: Annotated[Path | None, typer.Option()] = None,
        sheet: Annotated[Path | None, typer.Option()] = None,
        trace: Annotated[Path, typer.Option()] = Path("traces.jsonl"),
    ) -> None:
        from medbot import historysync

        as_of = parse_day(today, "--today") if today else date.today()
        historysync.run(as_of, calendar, mail, drive, sheet, trace)

    @group.command("schedule")
    def schedule(out: Annotated[Path, typer.Option()]) -> None:
        from medbot import cloudrun

        job_path, scheduler_path, commands = cloudrun.render(out)
        for command in commands:
            typer.echo(command)
        emit({"job": str(job_path), "scheduler": str(scheduler_path)})

    app.add_typer(group, name="history")
