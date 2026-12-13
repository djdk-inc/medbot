import copy
import json
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from tests.support.documents import text_pdf
from tests.support.medhome import ROOT, TODAY, build_home, last_json, medbot, ok

SECOND_EOB = [
    "Explanation of Benefits",
    "Provider: Bright Smile Dental",
    "Date of service: 2026-10-20",
    "Patient responsibility: $95.00",
]

RX_STATUS = {"prescriptions": [{"rx": "RX1", "drug": "Amoxicillin", "status": "ready", "date": "2026-12-01"}]}
SLOTS = {"slots": [{"provider": "Bright Smile Dental", "service": "cleaning", "start": "2026-12-20T09:00", "end": ""}]}

INPUTS = (
    "profile.toml",
    "charges/card.csv",
    "mail/messages.jsonl",
    "mail/attachments/a0/eob.pdf",
    "ledger.jsonl",
    "approvals/*.json",
    "outbox/*/claim.json",
    "outbox/*/*.txt",
    "rx/status.json",
    "slots.json",
    "secrets/gmail_token",
    "runs/*/report.json",
    "reports/latest.md",
)


def empty(data: bytes) -> bytes:
    return b""


def not_utf8(data: bytes) -> bytes:
    middle = data.find(b"\n", len(data) // 2)
    cut = middle + 1 if middle >= 0 else len(data) // 2
    return data[:cut] + b"CAF\xe9 \x80\xff" + data[cut:]


def truncated(data: bytes) -> bytes:
    return data[: max(1, len(data) // 2 - 3)]


def wrong_shape(data: bytes) -> bytes:
    return b'[1, "two", null]\n{"event": 3, "draft_id": [], "charge_ids": 7}\n'


CORRUPTIONS: dict[str, Callable[[bytes], bytes]] = {
    "empty": empty,
    "wrong-shape": wrong_shape,
    "not-utf8": not_utf8,
    "truncated": truncated,
}


def pending_ids(home: Path) -> list[str]:
    items = cast(list[dict[str, object]], last_json(home, "pending", "--json")["pending"])
    return [str(item["draft_id"]) for item in items]


@pytest.fixture(scope="module")
def settled_home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    home = build_home(tmp_path_factory.mktemp("settled") / "home")
    ok(home, "run", "--today", TODAY)
    first = pending_ids(home)
    assert len(first) == 1
    ok(home, "approve", first[0])
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.write("2026-10-20,95.00,BRIGHT SMILE DENT,1111,t7\n")
    (home / "mail" / "attachments" / "a0").mkdir(parents=True)
    (home / "mail" / "attachments" / "a0" / "eob.pdf").write_bytes(text_pdf(SECOND_EOB))
    message = {
        "id": "m7",
        "date": "2026-10-28",
        "from": "eob@insurer.example.com",
        "subject": "Your Explanation of Benefits from Bright Smile Dental",
        "body": "Attached.\n",
        "attachments": ["attachments/a0/eob.pdf"],
    }
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(message) + "\n")
    (home / "rx").mkdir()
    (home / "rx" / "status.json").write_text(json.dumps(RX_STATUS), encoding="utf-8")
    (home / "slots.json").write_text(json.dumps(SLOTS), encoding="utf-8")
    (home / "secrets").mkdir()
    (home / "secrets" / "gmail_token").write_text("synthetic-token\n", encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert len(pending_ids(home)) == 1
    assert list(home.glob("outbox/*/claim.json")) and list(home.glob("outbox/*/*.txt"))
    return home


def assert_clean(result: subprocess.CompletedProcess[str], command: str, where: str) -> None:
    assert "Traceback" not in result.stderr, where
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert all(line.startswith("medbot: ") for line in lines), f"{where}: {result.stderr}"
    if result.returncode == 0 or lines:
        return
    assert command == "check", where
    assert json.loads(result.stdout.splitlines()[-1])["violations"], where


@pytest.mark.parametrize("corruption", sorted(CORRUPTIONS))
@pytest.mark.parametrize("pattern", INPUTS)
def test_fr1_fr7_every_data_home_input_broken_stops_with_a_medbot_error_and_never_a_traceback(
    settled_home: Path, tmp_path: Path, pattern: str, corruption: str
) -> None:
    home = tmp_path / "home"
    shutil.copytree(settled_home, home)
    targets = sorted(home.glob(pattern))
    assert targets, pattern
    for target in targets:
        target.write_bytes(CORRUPTIONS[corruption](target.read_bytes()))
    ledger_before = (home / "ledger.jsonl").read_bytes()
    results = {
        "run": medbot(home, "run", "--today", TODAY),
        "check": medbot(home, "check"),
        "metric": medbot(home, "metric", "--today", TODAY),
        "pending": medbot(home, "pending"),
    }
    for command, result in results.items():
        assert_clean(result, command, f"{command} with {pattern} {corruption}")
    if results["run"].returncode != 0:
        assert results["metric"].returncode != 0
        assert results["metric"].stdout == ""
    ledger_after = (home / "ledger.jsonl").read_bytes()
    assert ledger_after[: len(ledger_before)] == ledger_before
    if pattern == "ledger.jsonl" and corruption != "empty":
        for command in ("run", "check"):
            assert results[command].stderr.startswith("medbot: ledger.jsonl: line "), results[command].stderr
        assert ledger_after == ledger_before


STRING_FOR_ARRAY = {
    "fsa.card_last4": ('card_last4 = ["4242"]', 'card_last4 = "4242"'),
    "fsa.status_senders": ('status_senders = ["claims@fsa.example.com"]', 'status_senders = "claims@fsa.example.com"'),
    "provider[1].aliases": ('aliases = ["BRIGHT SMILE DENT"]', 'aliases = "BRIGHT SMILE DENT"'),
}


@pytest.mark.parametrize("key", sorted(STRING_FOR_ARRAY))
def test_fr7_a_profile_string_where_an_array_is_documented_is_refused_and_never_read_letter_by_letter(
    tmp_path: Path, key: str
) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft = pending_ids(home)[0]
    before, after = STRING_FOR_ARRAY[key]
    profile = home / "profile.toml"
    text = profile.read_text(encoding="utf-8")
    assert before in text
    profile.write_text(text.replace(before, after, 1), encoding="utf-8")
    ledger_before = (home / "ledger.jsonl").read_bytes()
    for args in (("run", "--today", TODAY), ("metric", "--today", TODAY), ("approve", draft)):
        result = medbot(home, *args)
        assert result.returncode == 1, (args, result.stdout)
        lines = result.stderr.splitlines()
        assert len(lines) == 1, (args, result.stderr)
        assert lines[0].startswith(f"medbot: profile.toml: {key}: a string (expected an array of"), lines[0]
        assert result.stdout == "", args
    assert (home / "ledger.jsonl").read_bytes() == ledger_before


EXAMPLE_PROFILE = ROOT / "docs" / "profile.example.toml"
DOCUMENTED_TYPES = {
    "person": "table",
    "person.name": "string",
    "fsa": "table",
    "fsa.administrator": "string",
    "fsa.plan_year_start": "date",
    "fsa.plan_year_end": "date",
    "fsa.runout_days": "integer",
    "fsa.card_last4": "strings",
    "fsa.status_senders": "strings",
    "insurance": "table",
    "insurance.payer": "string",
    "insurance.member_id": "string",
    "google": "table",
    "google.auth": "string",
    "provider": "tables",
    "provider[]": "table",
    "provider[].name": "string",
    "provider[].category": "string",
    "provider[].aliases": "strings",
    "provider[].portal": "string",
}
REQUIRED = {
    "fsa": "fsa.plan_year_start",
    "fsa.plan_year_start": "fsa.plan_year_start",
    "fsa.plan_year_end": "fsa.plan_year_end",
    "provider[].name": "provider[1].name",
    "provider[].category": "provider[1].category",
}
ACCEPTS = {
    "string": {"string"},
    "date": {"string", "date"},
    "integer": {"integer"},
    "strings": {"array"},
    "table": {"table"},
    "tables": {"array"},
}
SAMPLES: dict[str, object] = {
    "string": "x",
    "integer": 7,
    "float": 1.5,
    "boolean": True,
    "array": ["x"],
    "table": {"x": "y"},
    "date": date(2026, 1, 1),
}
BAD_VALUES: dict[str, list[object]] = {
    "fsa.runout_days": [-1, 9223372036854775807],
    "fsa.card_last4": [["424"], ["42a2"], ["42424"]],
    "google.auth": ["magic"],
}
Key = tuple[str | int, ...]
Swap = tuple[str, dict[str, Any], str | None]


def example_profile() -> dict[str, Any]:
    return tomllib.loads(EXAMPLE_PROFILE.read_text(encoding="utf-8"))


def key_paths(document: dict[str, Any]) -> list[Key]:
    paths: list[Key] = []
    for name, value in document.items():
        paths.append((name,))
        if isinstance(value, dict):
            paths += [(name, key) for key in cast(dict[str, object], value)]
        elif isinstance(value, list):
            first = cast(dict[str, object], cast(list[object], value)[0])
            paths += [(name, 0), *((name, 0, key) for key in first)]
    return paths


def dotted(path: Key) -> str:
    text = ""
    for part in path:
        if isinstance(part, int):
            text += f"[{part + 1}]"
        else:
            text += f".{part}" if text else part
    return text


def documented(path: Key) -> str:
    return dotted(path).replace("[1]", "[]")


def toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float | str):
        return json.dumps(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in cast(list[object], value)) + "]"
    table = cast(dict[str, object], value)
    return "{" + ", ".join(f"{key} = {toml_value(item)}" for key, item in table.items()) + "}"


def array_of_tables(value: object) -> bool:
    items = cast(list[object], value) if isinstance(value, list) else []
    return bool(items) and all(isinstance(item, dict) for item in items)


def toml_lines(header: str, table: dict[str, Any]) -> list[str]:
    return ["", header, *(f"{key} = {toml_value(value)}" for key, value in table.items())]


def toml_text(document: dict[str, Any]) -> str:
    lines = [
        f"{key} = {toml_value(value)}"
        for key, value in document.items()
        if not isinstance(value, dict) and not array_of_tables(value)
    ]
    for key, value in document.items():
        if isinstance(value, dict):
            lines += toml_lines(f"[{key}]", cast(dict[str, Any], value))
        elif array_of_tables(value):
            for table in cast(list[dict[str, Any]], value):
                lines += toml_lines(f"[[{key}]]", table)
    return "\n".join(lines) + "\n"


def value_at(document: dict[str, Any], path: Key) -> Any:
    found: Any = document
    for part in path:
        found = found[part]
    return found


def with_value(document: dict[str, Any], path: Key, value: object) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    value_at(changed, path[:-1])[path[-1]] = value
    return changed


def without(document: dict[str, Any], path: Key) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    del value_at(changed, path[:-1])[path[-1]]
    return changed


def swaps(document: dict[str, Any], path: Key) -> list[Swap]:
    kind = DOCUMENTED_TYPES[documented(path)]
    original = value_at(document, path)
    key = dotted(path)
    found: list[Swap] = []
    for sample_kind, sample in SAMPLES.items():
        if sample_kind not in ACCEPTS[kind]:
            found.append((sample_kind, with_value(document, path, sample), key))
        elif sample_kind == "date":
            found.append((sample_kind, with_value(document, path, date.fromisoformat(str(original))), None))
        else:
            found.append((sample_kind, with_value(document, path, original), None))
    if kind == "strings":
        found.append(("array of integers", with_value(document, path, [7]), key))
    if kind == "tables":
        found.append(("array of integers", with_value(document, path, [7]), f"{key}[1]"))
    if kind == "table":
        found.append(("unknown key", with_value(document, (*path, "x"), "y"), f"{key}.x"))
    found += [(f"value {value!r}", with_value(document, path, value), key) for value in BAD_VALUES.get(key, [])]
    if not isinstance(path[-1], int):
        found.append(("missing", without(document, path), REQUIRED.get(documented(path))))
    return found


@pytest.fixture(scope="module")
def example_home(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, object]]:
    home = build_home(tmp_path_factory.mktemp("example") / "home")
    shutil.copyfile(EXAMPLE_PROFILE, home / "profile.toml")
    baseline = tmp_path_factory.mktemp("baseline") / "home"
    shutil.copytree(home, baseline)
    return home, last_json(baseline, "run", "--today", TODAY)


def test_fr7_the_profile_schema_names_every_key_in_the_example() -> None:
    assert {documented(path) for path in key_paths(example_profile())} == set(DOCUMENTED_TYPES)


@pytest.mark.parametrize("path", key_paths(example_profile()), ids=dotted)
def test_fr7_every_profile_key_with_every_wrong_type_is_refused_in_one_line_or_read_as_documented(
    example_home: tuple[Path, dict[str, object]], tmp_path: Path, path: Key
) -> None:
    template, baseline = example_home
    for number, (label, document, refused_key) in enumerate(swaps(example_profile(), path)):
        home = tmp_path / str(number)
        shutil.copytree(template, home)
        (home / "profile.toml").write_text(toml_text(document), encoding="utf-8")
        result = medbot(home, "run", "--today", TODAY)
        where = f"{dotted(path)} as {label}: {result.stderr}"
        assert "Traceback" not in result.stderr, where
        if refused_key is None:
            assert result.returncode == 0, where
            if label != "missing":
                summary = json.loads(result.stdout.splitlines()[-1])
                assert summary["unclaimed_fsa_usd_gt30d"] == baseline["unclaimed_fsa_usd_gt30d"], where
                assert summary["open_items"] == baseline["open_items"], where
            continue
        assert result.returncode == 1, where
        lines = result.stderr.splitlines()
        assert len(lines) == 1, where
        assert lines[0].startswith("medbot: "), where
        assert f"profile.toml: {refused_key}: " in lines[0] and "(expected " in lines[0], where
        assert not list(home.glob("ledger.jsonl")), where


DEPTH = 100_000
DEEP_LIST = b"[" * DEPTH + b"]" * DEPTH
DEEP_OBJECT = b'{"a":' * DEPTH + b"1" + b"}" * DEPTH
HUGE = b"9" * 5000
EOB_HEAD = b'{"id":"n9","date":"2026-10-28","from":"eob@insurer.example.com","subject":"Your EOB",'


def appended(line: bytes) -> Callable[[bytes], bytes]:
    return lambda data: data + line + b"\n"


def replaced(content: bytes) -> Callable[[bytes], bytes]:
    return lambda data: content


def extra_key(raw: bytes) -> Callable[[bytes], bytes]:
    return lambda data: data.rstrip().removesuffix(b"}") + b', "zz": ' + raw + b"}\n"


def rx_row(field: bytes) -> bytes:
    return (
        b'{"prescriptions": [{"rx": ' + field + b', "drug": "Amoxicillin", "status": "ready", "date": "2026-12-01"}]}'
    )


def charge_row(amount: bytes, merchant: bytes = b"ELM ST PRIMARY") -> bytes:
    return b"2026-10-21," + amount + b"," + merchant + b",1111,t8"


TAMPERED: dict[str, tuple[str, Callable[[bytes], bytes] | None]] = {
    "ledger-deep-list": ("ledger.jsonl", appended(DEEP_LIST)),
    "ledger-deep-object": ("ledger.jsonl", appended(DEEP_OBJECT)),
    "ledger-huge-integer": (
        "ledger.jsonl",
        appended(b'{"event": "candidate", "charge_id": "C-x", "amount_cents": ' + HUGE + b"}"),
    ),
    "ledger-nan-amount": ("ledger.jsonl", appended(b'{"event": "candidate", "charge_id": "C-x", "amount_cents": NaN}')),
    "ledger-infinite-amount": (
        "ledger.jsonl",
        appended(b'{"event": "candidate", "charge_id": "C-x", "amount_cents": -Infinity}'),
    ),
    "ledger-overflowing-amount": (
        "ledger.jsonl",
        appended(b'{"event": "candidate", "charge_id": "C-x", "amount_cents": 1e999}'),
    ),
    "ledger-list-event": (
        "ledger.jsonl",
        appended(b'{"event": ["drafted"], "draft_id": "D-x", "charge_ids": ["C-x"]}'),
    ),
    "ledger-integer-charge-ids": (
        "ledger.jsonl",
        appended(b'{"event": "drafted", "draft_id": "D-x", "charge_ids": 7}'),
    ),
    "ledger-lone-surrogate": ("ledger.jsonl", appended(b'{"event": "candidate", "charge_id": "\\ud800"}')),
    "mail-deep-list": ("mail/messages.jsonl", appended(DEEP_LIST)),
    "mail-deep-object": ("mail/messages.jsonl", appended(DEEP_OBJECT)),
    "mail-huge-integer": ("mail/messages.jsonl", appended(EOB_HEAD + b'"body": ' + HUGE + b"}")),
    "mail-lone-surrogate": (
        "mail/messages.jsonl",
        appended(
            EOB_HEAD + b'"body": "Provider: Bright Smile Dental \\ud800\\nDate of service: 2026-10-20\\n'
            b'Patient responsibility: $95.00\\n"}'
        ),
    ),
    "mail-lone-surrogate-in-status-mail": (
        "mail/messages.jsonl",
        appended(
            b'{"id": "n8", "date": "2026-12-08", "from": "claims@fsa.example.com", "subject": "Claim received", '
            b'"body": "Claim received. \\ud800\\nDate of service: 2026-09-02\\nClaim amount: $180.00\\n"}'
        ),
    ),
    "mail-nul-attachment-path": (
        "mail/messages.jsonl",
        appended(
            EOB_HEAD + b'"body": "Provider: Bright Smile Dental\\n", "attachments": ["attachments/a0/e\\u0000ob.pdf"]}'
        ),
    ),
    "mail-overlong-attachment-path": (
        "mail/messages.jsonl",
        appended(EOB_HEAD + b'"body": "Provider: Bright Smile Dental\\n", "attachments": ["' + b"a" * 5000 + b'"]}'),
    ),
    "approval-deep-list": ("approvals/*.json", replaced(DEEP_LIST)),
    "approval-deep-object": ("approvals/*.json", replaced(DEEP_OBJECT)),
    "approval-huge-integer": ("approvals/*.json", extra_key(HUGE)),
    "approval-lone-surrogate": ("approvals/*.json", extra_key(b'"\\ud800"')),
    "claim-deep-list": ("outbox/*/claim.json", replaced(DEEP_LIST)),
    "claim-huge-integer": ("outbox/*/claim.json", extra_key(HUGE)),
    "claim-nan": ("outbox/*/claim.json", extra_key(b"NaN")),
    "rx-deep-list": ("rx/status.json", replaced(DEEP_LIST)),
    "rx-deep-object": ("rx/status.json", replaced(b'{"prescriptions": ' + DEEP_LIST + b"}")),
    "rx-huge-integer": ("rx/status.json", replaced(rx_row(HUGE))),
    "rx-lone-surrogate": ("rx/status.json", replaced(rx_row(b'"\\ud800"'))),
    "rx-nan": ("rx/status.json", replaced(rx_row(b"NaN"))),
    "csv-huge-field": ("charges/card.csv", appended(charge_row(b"1.00", b"A" * 140_000))),
    "csv-nan-amount": ("charges/card.csv", appended(charge_row(b"NaN"))),
    "csv-signalling-nan-amount": ("charges/card.csv", appended(charge_row(b"sNaN"))),
    "csv-infinite-amount": ("charges/card.csv", appended(charge_row(b"Infinity"))),
    "csv-overflowing-amount": ("charges/card.csv", appended(charge_row(b"1E+999999999"))),
    "profile-huge-integer": ("profile.toml", lambda data: data.replace(b"runout_days = 90", b"runout_days = " + HUGE)),
    "profile-deep-array": ("profile.toml", appended(b"x = " + b"[" * 3000 + b"]" * 3000)),
    "report-directory": ("reports/latest.md", None),
}


@pytest.mark.parametrize("case", sorted(TAMPERED))
def test_fr7_tampered_values_in_any_input_stop_with_a_medbot_error_and_leave_the_ledger_as_it_is(
    settled_home: Path, tmp_path: Path, case: str
) -> None:
    home = tmp_path / "home"
    shutil.copytree(settled_home, home)
    draft = pending_ids(home)[0]
    packaged = next(home.glob("outbox/*/claim.json")).parent.name
    pattern, tamper = TAMPERED[case]
    targets = sorted(home.glob(pattern))
    assert targets, pattern
    for target in targets:
        if tamper is None:
            target.unlink()
            target.mkdir()
            continue
        changed = tamper(target.read_bytes())
        assert changed != target.read_bytes(), case
        target.write_bytes(changed)
    ledger_before = (home / "ledger.jsonl").read_bytes()
    results = {
        "run": medbot(home, "run", "--today", TODAY),
        "check": medbot(home, "check"),
        "metric": medbot(home, "metric", "--today", TODAY),
        "pending": medbot(home, "pending"),
        "approve": medbot(home, "approve", draft),
        "submit": medbot(home, "submit", packaged, "--recorded", str(tmp_path / "recorded")),
    }
    for command, result in results.items():
        assert_clean(result, command, f"{command} with {case}")
    if results["run"].returncode != 0:
        assert results["metric"].returncode != 0 and results["metric"].stdout == "", case
    ledger_after = (home / "ledger.jsonl").read_bytes()
    assert ledger_after[: len(ledger_before)] == ledger_before
    if pattern == "ledger.jsonl":
        for command in ("run", "check"):
            assert results[command].stderr.startswith("medbot: ledger.jsonl: line "), results[command].stderr
        assert ledger_after == ledger_before
