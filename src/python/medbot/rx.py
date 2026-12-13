import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any, Protocol, cast

import typer

from medbot import ledger
from medbot.effects import Receipt, append_jsonl, effect_id, emit, read_jsonl
from medbot.home import MedbotError, config, resolve_home, strict_json
from medbot.outbox import Draft, queue

Day = date
STATUSES = ("sent", "in_progress", "ready", "picked_up")
TRACE_DEFAULT = Path("traces.jsonl")
AT_PHARMACY = frozenset({"sent", "in_progress"})


class RxUnavailable(Exception):
    def __init__(self, expected: str, actual: str) -> None:
        super().__init__(actual)
        self.expected = expected
        self.actual = actual


@dataclass(frozen=True)
class Prescription:
    rx: str
    drug: str
    status: str
    date: str

    def when(self) -> Day:
        try:
            return date.fromisoformat(self.date)
        except ValueError as error:
            raise MedbotError(f"prescription {self.rx} has a bad date {self.date!r}") from error

    def payload(self) -> dict[str, str]:
        return {"rx": self.rx, "drug": self.drug, "status": self.status, "date": self.date}


class RxBackend(Protocol):
    def prescriptions(self) -> list[Prescription]: ...


def validated(items: list[Prescription]) -> list[Prescription]:
    for item in items:
        if item.status not in STATUSES:
            raise MedbotError(
                f"prescription {item.rx} has status {item.status!r}; expected one of {', '.join(STATUSES)}"
            )
        item.when()
    return items


class RecordedBackend:
    def __init__(self, path: Path) -> None:
        self.path = path

    def prescriptions(self) -> list[Prescription]:
        if not self.path.is_file():
            raise MedbotError(f"prescription status file {self.path} does not exist")
        try:
            data: Any = strict_json(self.path.read_text(encoding="utf-8"))
        except ValueError as error:
            raise MedbotError(f"prescription status file {self.path} is not JSON") from error
        raw: Any = cast(dict[str, Any], data).get("prescriptions") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            raise MedbotError(f"prescription status file {self.path} has no prescriptions list")
        return validated([prescription(row) for row in cast(list[Any], raw)])


def prescription(row: Any) -> Prescription:
    keys = ("rx", "drug", "status", "date")
    if not isinstance(row, dict) or any(key not in row for key in keys):
        raise MedbotError(f"prescription {json.dumps(row)} needs {', '.join(keys)}")
    found = cast(dict[str, Any], row)
    return Prescription(*(str(found[key]) for key in keys))


class WalgreensAppBackend:
    def prescriptions(self) -> list[Prescription]:
        raise RxUnavailable(
            "Walgreens prescription status",
            "no Walgreens status API; the Walgreens app on the phone is a Mac-only step not wired yet",
        )


def latest(items: list[Prescription]) -> dict[str, Prescription]:
    found: dict[str, Prescription] = {}
    for item in items:
        known = found.get(item.rx)
        if known is None or item.when() >= known.when():
            found[item.rx] = item
    return found


def ready_since(items: list[Prescription], rx: str) -> Prescription | None:
    since: Prescription | None = None
    for item in sorted((item for item in items if item.rx == rx), key=lambda item: item.when()):
        if item.status != "ready":
            since = None
        elif since is None:
            since = item
    return since


def nudges(items: list[Prescription], today: date, days: int) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for rx in latest(items):
        since = ready_since(items, rx)
        if since is not None and (today - since.when()).days > days:
            rows.append({"nudge": "pickup", "rx": rx, "drug": since.drug, "ready_since": since.date})
    return rows


def nudge_days() -> int:
    return int(config()["ready_nudge_days"])


def nudge_rows(path: Path, today: date) -> list[dict[str, str]]:
    return nudges(RecordedBackend(path).prescriptions(), today, nudge_days())


def nudge_lines(path: Path, today: date) -> list[str]:
    return [
        f"- pick up: {row['rx']} {row['drug']} ready at the pharmacy since {row['ready_since']}"
        for row in nudge_rows(path, today)
    ]


REFILL_TEXT = ("rx", "drug", "prescriber", "portal", "pharmacy")


def refill_row(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise MedbotError(f"refill {json.dumps(raw)} is not an object")
    row = cast(dict[str, Any], raw)
    for key in REFILL_TEXT:
        if not isinstance(row.get(key), str) or not str(row[key]).strip():
            raise MedbotError(f"refill {json.dumps(row)} needs {key}")
    supply = row.get("days_supply")
    if isinstance(supply, bool) or not isinstance(supply, int) or supply < 1:
        raise MedbotError(f"refill {row['rx']} days_supply must be a positive whole number of days")
    try:
        date.fromisoformat(str(row.get("last_fill")))
    except ValueError as error:
        raise MedbotError(f"refill {row['rx']} last_fill must be YYYY-MM-DD") from error
    return row


def refill_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise MedbotError(f"refills file {path} does not exist")
    try:
        raw = read_jsonl(path)
    except ValueError as error:
        raise MedbotError(f"refills file {path} has a line that is not JSON") from error
    unique: dict[str, dict[str, Any]] = {}
    for item in raw:
        row = refill_row(item)
        unique.setdefault(str(row["rx"]), row)
    return list(unique.values())


def cycle_state(trace: list[dict[str, Any]], rx: str) -> tuple[str | None, list[dict[str, Any]]]:
    mine = [row for row in trace if row.get("rx") == rx and row.get("result") == "Applied"]
    closed = [row for row in mine if row.get("kind") == "refill_closed"]
    closed_cycles = {str(row["cycle"]) for row in closed}
    open_cycles = [str(row["cycle"]) for row in mine if row.get("kind") == "refill_requested"]
    open_cycles = [cycle for cycle in open_cycles if cycle not in closed_cycles]
    return (open_cycles[-1] if open_cycles else None), closed


def step_line(row: dict[str, Any], cycle: str, step: str, result: str, draft_id: str | None) -> dict[str, Any]:
    line: dict[str, Any] = {"rx": str(row["rx"]), "cycle": cycle, "step": step, "result": result}
    if draft_id is not None:
        line["draft_id"] = draft_id
    return line


class LoopTrace:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows = read_jsonl(path)

    def applied(self) -> frozenset[str]:
        return frozenset(str(row["id"]) for row in self.rows if row.get("result") == "Applied")

    def add(self, row: dict[str, Any]) -> None:
        self.rows.append(row)
        append_jsonl(self.path, [row])


def apply_effect(trace: LoopTrace, kind: str, rx: str, cycle: str, extra: dict[str, Any]) -> bool:
    identity = effect_id(kind, rx, cycle)
    if identity in trace.applied():
        return False
    trace.add({"id": identity, "kind": kind, "rx": rx, "cycle": cycle, **extra, "result": "Applied"})
    return True


def draft_cycle(row: dict[str, Any], due: date, outbox: Path, trace: LoopTrace) -> dict[str, Any]:
    rx = str(row["rx"])
    drug = str(row["drug"])
    identity = effect_id("refill_requested", rx, due.isoformat())
    text = f"Please send a refill of {drug} to {row['pharmacy']}. Prescription {rx}."
    draft = Draft(identity, "refill", str(row["portal"]), str(row["prescriber"]), drug, due.isoformat(), text)
    queue(outbox, draft)
    extra = {"draft_id": identity}
    apply_effect(trace, "refill_requested", rx, due.isoformat(), extra)
    return step_line(row, due.isoformat(), "drafted", "Applied", identity)


def advance(
    row: dict[str, Any],
    cycle: str,
    items: list[Prescription],
    today: date,
    ledger_path: Path,
    trace: LoopTrace,
) -> list[dict[str, Any]]:
    rx = str(row["rx"])
    draft_id = effect_id("refill_requested", rx, cycle)
    counting = [item for item in items if item.rx == rx and item.when() >= date.fromisoformat(cycle)]
    picked = sorted((item for item in counting if item.status == "picked_up"), key=lambda item: item.when())
    newest = picked[0] if picked else latest(counting).get(rx)
    if newest is None:
        return [step_line(row, cycle, "drafted", "AlreadyApplied", draft_id)]
    out: list[dict[str, Any]] = []
    if newest.status in AT_PHARMACY:
        done = apply_effect(trace, "refill_at_pharmacy", rx, cycle, {})
        out.append(step_line(row, cycle, "at_pharmacy", "Applied" if done else "AlreadyApplied", draft_id))
    elif newest.status == "ready":
        done = apply_effect(trace, "refill_ready", rx, cycle, {})
        out.append(step_line(row, cycle, "ready", "Applied" if done else "AlreadyApplied", draft_id))
        out += nudges(counting, today, nudge_days())
    else:
        extra = {"picked_up": newest.date}
        done = apply_effect(trace, "refill_closed", rx, cycle, extra)
        if done:
            ledger.append(ledger_path, [{"event": "refill_closed", "rx": rx, "cycle": cycle, "picked_up": newest.date}])
        out.append(step_line(row, cycle, "closed", "Applied" if done else "AlreadyApplied", draft_id))
    return out


MAX_CYCLES = 400


def refill_one(
    row: dict[str, Any],
    items: list[Prescription],
    today: date,
    outbox: Path,
    trace: LoopTrace,
    ledger_path: Path,
) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for _ in range(MAX_CYCLES):
        step = refill_step(row, items, today, outbox, trace, ledger_path)
        lines += step
        if step[0]["step"] != "closed" or step[0]["result"] != "Applied":
            break
    return lines


def refill_step(
    row: dict[str, Any],
    items: list[Prescription],
    today: date,
    outbox: Path,
    trace: LoopTrace,
    ledger_path: Path,
) -> list[dict[str, Any]]:
    rx = str(row["rx"])
    cycle, closed = cycle_state(trace.rows, rx)
    if cycle is not None:
        return advance(row, cycle, items, today, ledger_path, trace)
    fills = [date.fromisoformat(str(row["last_fill"]))]
    fills += [date.fromisoformat(str(item["picked_up"])) for item in closed if item.get("picked_up")]
    due = max(fills) + timedelta(days=int(row["days_supply"]))
    if today < due:
        return [{"rx": rx, "cycle": due.isoformat(), "step": "not_due"}]
    drafted = draft_cycle(row, due, outbox, trace)
    moved = advance(row, due.isoformat(), items, today, ledger_path, trace)
    return moved if moved[0]["step"] != "drafted" else [drafted]


rx_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Prescriptions.")


@rx_app.command("status")
def status(recorded: Annotated[Path | None, typer.Option()] = None) -> None:
    backend: RxBackend = RecordedBackend(recorded) if recorded is not None else WalgreensAppBackend()
    try:
        items = validated(backend.prescriptions())
    except RxUnavailable as error:
        emit(Receipt("Failed", expected=error.expected, actual=error.actual).payload())
        return
    for item in items:
        typer.echo(f"{item.rx} {item.drug}: {item.status} since {item.date}")
    emit({"prescriptions": [item.payload() for item in items]})


@rx_app.command("refill")
def refill(
    today: Annotated[str, typer.Option("--today")],
    refills: Annotated[Path, typer.Option("--refills")],
    rx: Annotated[Path, typer.Option("--rx")],
    outbox: Annotated[Path, typer.Option("--outbox")],
    trace: Annotated[Path, typer.Option("--trace")] = TRACE_DEFAULT,
    ledger_file: Annotated[Path | None, typer.Option("--ledger")] = None,
) -> None:
    try:
        as_of = date.fromisoformat(today)
    except ValueError as error:
        raise MedbotError(f"--today must be YYYY-MM-DD, not {today!r}") from error
    items = RecordedBackend(rx).prescriptions()
    ledger_path = ledger_file if ledger_file is not None else resolve_home().ledger
    memory = LoopTrace(trace)
    for row in refill_rows(refills):
        for line in refill_one(row, items, as_of, outbox, memory, ledger_path):
            emit(line)


def register(app: typer.Typer) -> None:
    app.add_typer(rx_app, name="rx")
