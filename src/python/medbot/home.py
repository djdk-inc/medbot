import json
import math
import os
import re
import subprocess
import tomllib
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = ROOT / "config" / "default.toml"
USER_CONFIG = Path("~/.config/medbot/config.toml").expanduser()
GOOGLE_SCOPES = ",".join(
    [
        "https://www.googleapis.com/auth/cloud-platform",
        "https://www.googleapis.com/auth/calendar",
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/gmail.readonly",
    ]
)
METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
GCLOUD_TOKEN = ("gcloud", "auth", "application-default", "print-access-token")
ISO_DAY = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
CARD_LAST4 = re.compile(r"[0-9]{4}")
LONGEST_RUNOUT_DAYS = 3650
INTEGER_DIGITS = 4300
JSON_DEPTH = 64


class MedbotError(Exception):
    pass


class JsonProblem(ValueError):
    pass


def iso_day(value: str) -> date | None:
    found = ISO_DAY.fullmatch(value)
    if found is None:
        return None
    try:
        return date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
    except ValueError:
        return None


def parse_day(value: str, flag: str) -> date:
    found = iso_day(value)
    if found is None:
        raise MedbotError(f"{flag} must be YYYY-MM-DD, got {value!r}")
    return found


def parse_moment(value: str, flag: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise MedbotError(f"{flag} must be an ISO date or time like 2026-12-18T10:00, got {value!r}") from error


@dataclass(frozen=True)
class Provider:
    name: str
    category: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Profile:
    person: str
    administrator: str
    plan_year_start: date
    plan_year_end: date
    runout_days: int
    fsa_cards: frozenset[str]
    status_senders: frozenset[str]
    providers: tuple[Provider, ...]
    insurance_payer: str = ""
    member_id: str = ""


@dataclass(frozen=True)
class Home:
    root: Path

    @property
    def ledger(self) -> Path:
        return self.root / "ledger.jsonl"

    @property
    def charges(self) -> Path:
        return self.root / "charges"

    @property
    def mail(self) -> Path:
        return self.root / "mail" / "messages.jsonl"

    @property
    def approvals(self) -> Path:
        return self.root / "approvals"

    @property
    def outbox(self) -> Path:
        return self.root / "outbox"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def gmail_token(self) -> Path:
        return self.root / "secrets" / "gmail_token"

    @property
    def google_token(self) -> Path:
        return self.root / "secrets" / "google_token"

    def portal_session(self, portal: str) -> Path:
        return self.root / "secrets" / "portals" / f"{portal}.json"

    @property
    def profile_path(self) -> Path:
        return self.root / "profile.toml"


def utf8_text(path: Path, label: str) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        line = data.count(b"\n", 0, error.start) + 1
        raise MedbotError(
            f"{label}: not UTF-8 text (byte 0x{data[error.start]:02x} on line {line}); save it as UTF-8 and run again"
        ) from None


def read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(utf8_text(path, str(path)))
    except tomllib.TOMLDecodeError as error:
        raise MedbotError(f"{path} is not valid TOML: {error}") from error
    except RecursionError:
        raise MedbotError(f"{path} is not valid TOML: arrays or tables nested too deeply") from None
    except ValueError:
        raise MedbotError(f"{path} is not valid TOML: an integer over {INTEGER_DIGITS} digits") from None


def kind_of(value: object, table: str = "a table") -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, int):
        return "an integer"
    if isinstance(value, float):
        return "a float"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list):
        return "an array"
    if isinstance(value, dict):
        return table
    if isinstance(value, datetime):
        return "a date-time"
    return "a date" if isinstance(value, date) else "a time"


def json_integer(text: str) -> int:
    digits = len(text.lstrip("-"))
    if digits > INTEGER_DIGITS:
        raise JsonProblem(f"an integer of {digits} digits")
    return int(text)


def json_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise JsonProblem(f"the number {text[:24]} is out of range")
    return value


def json_constant(text: str) -> object:
    raise JsonProblem(f"{text} is not a number")


def require_text(value: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise JsonProblem("a lone surrogate escape such as \\ud800 is not text") from None


def require_plain(found: object) -> None:
    waiting: list[tuple[object, int]] = [(found, 0)]
    while waiting:
        value, depth = waiting.pop()
        if depth > JSON_DEPTH:
            raise JsonProblem(f"nested deeper than {JSON_DEPTH} levels")
        if isinstance(value, str):
            require_text(value)
        elif isinstance(value, list):
            waiting += [(item, depth + 1) for item in cast(list[object], value)]
        elif isinstance(value, dict):
            for key, item in cast(dict[str, object], value).items():
                require_text(key)
                waiting.append((item, depth + 1))


def strict_json(text: str) -> object:
    try:
        found: object = json.loads(text, parse_int=json_integer, parse_float=json_float, parse_constant=json_constant)
    except RecursionError:
        raise JsonProblem("nested too deeply") from None
    except json.JSONDecodeError as error:
        raise JsonProblem(error.msg) from None
    require_plain(found)
    return found


def config() -> dict[str, Any]:
    merged = read_toml(DEFAULT_CONFIG)
    if USER_CONFIG.exists():
        merged.update(read_toml(USER_CONFIG))
    if os.environ.get("MEDBOT_HISTORY_SHEET_ID"):
        merged["history_sheet_id"] = os.environ["MEDBOT_HISTORY_SHEET_ID"]
    return merged


def home_root() -> Path:
    return Path(os.environ.get("MEDBOT_HOME") or str(config()["data_home"])).expanduser()


def resolve_home() -> Home:
    root = home_root()
    if not (root / "profile.toml").is_file():
        raise MedbotError(f"data home {root} has no profile.toml; set MEDBOT_HOME or data_home in {USER_CONFIG}")
    return Home(root)


ProfileCheck = Callable[[str, object], None]


def profile_error(key: str, wrong: str, expected: str) -> MedbotError:
    return MedbotError(f"profile.toml: {key}: {wrong} (expected {expected})")


def need_text(key: str, value: object) -> None:
    if not isinstance(value, str):
        raise profile_error(key, kind_of(value), "a string")


def need_texts(key: str, value: object) -> None:
    if not isinstance(value, list):
        raise profile_error(key, kind_of(value), "an array of strings")
    for number, item in enumerate(cast(list[object], value), start=1):
        if not isinstance(item, str):
            raise profile_error(key, f"item {number} is {kind_of(item)}", "an array of strings")


def need_cards(key: str, value: object) -> None:
    expected = 'an array of 4-digit strings, like ["4242"]'
    if not isinstance(value, list):
        raise profile_error(key, kind_of(value), expected)
    for number, item in enumerate(cast(list[object], value), start=1):
        if not isinstance(item, str):
            raise profile_error(key, f"item {number} is {kind_of(item)}", expected)
        if CARD_LAST4.fullmatch(item) is None:
            raise profile_error(key, f"item {number} is {item!r}", expected)


def need_day(key: str, value: object) -> None:
    if isinstance(value, datetime) or not isinstance(value, str | date):
        raise profile_error(key, kind_of(value), "a YYYY-MM-DD date")


def need_days(key: str, value: object) -> None:
    expected = f"a whole number of days from 0 to {LONGEST_RUNOUT_DAYS}"
    if isinstance(value, bool) or not isinstance(value, int):
        raise profile_error(key, kind_of(value), expected)
    if not 0 <= value <= LONGEST_RUNOUT_DAYS:
        raise profile_error(key, f"{value} is out of range", expected)


def need_auth(key: str, value: object) -> None:
    need_text(key, value)
    if value not in ("gcloud", "token_file"):
        raise profile_error(key, repr(value), '"gcloud" or "token_file"')


PROFILE_TABLES: dict[str, dict[str, ProfileCheck]] = {
    "person": {"name": need_text},
    "fsa": {
        "administrator": need_text,
        "plan_year_start": need_day,
        "plan_year_end": need_day,
        "runout_days": need_days,
        "card_last4": need_cards,
        "status_senders": need_texts,
    },
    "insurance": {"payer": need_text, "member_id": need_text},
    "google": {"auth": need_auth},
}
PROVIDER_KEYS: dict[str, ProfileCheck] = {
    "name": need_text,
    "category": need_text,
    "aliases": need_texts,
    "portal": need_text,
}
PROVIDER_REQUIRED = ("name", "category")


def checked_table(key: str, value: object, schema: Mapping[str, ProfileCheck], written: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise profile_error(key, kind_of(value), f"a table, written {written}")
    table = cast(dict[str, Any], value)
    for name, item in table.items():
        check = schema.get(name)
        if check is None:
            raise profile_error(f"{key}.{name}", "not a profile.toml key", f"one of {', '.join(schema)}")
        check(f"{key}.{name}", item)
    return table


def check_providers(value: object) -> None:
    if not isinstance(value, list):
        raise profile_error("provider", kind_of(value), "an array of tables, written [[provider]]")
    for number, item in enumerate(cast(list[object], value), start=1):
        key = f"provider[{number}]"
        table = checked_table(key, item, PROVIDER_KEYS, "[[provider]]")
        for name in PROVIDER_REQUIRED:
            if name not in table:
                raise profile_error(f"{key}.{name}", "missing", "a string")


def checked_profile(path: Path) -> dict[str, Any]:
    data = read_toml(path)
    for name, value in data.items():
        if name == "provider":
            check_providers(value)
        elif name in PROFILE_TABLES:
            checked_table(name, value, PROFILE_TABLES[name], f"[{name}]")
        else:
            raise profile_error(name, "not a profile.toml key", f"one of {', '.join([*PROFILE_TABLES, 'provider'])}")
    return data


def profile_day(fsa: dict[str, Any], key: str) -> date:
    if key not in fsa:
        raise MedbotError(
            f"NEEDS DAVID: profile.toml: fsa.{key}: missing from [fsa] (expected a YYYY-MM-DD date); "
            "fill it in from docs/profile.example.toml"
        )
    value: object = fsa[key]
    if isinstance(value, date):
        return value
    found = iso_day(str(value))
    if found is None:
        raise MedbotError(f"profile.toml: [fsa] {key} must be YYYY-MM-DD, got {str(value)!r}")
    return found


def load_profile(home: Home) -> Profile:
    data = checked_profile(home.profile_path)
    person = cast(dict[str, Any], data.get("person", {}))
    fsa = cast(dict[str, Any], data.get("fsa", {}))
    insurance = cast(dict[str, Any], data.get("insurance", {}))
    providers = tuple(
        Provider(
            name=str(item["name"]),
            category=str(item["category"]),
            aliases=tuple(str(alias) for alias in cast(list[Any], item.get("aliases", []))),
        )
        for item in cast(list[dict[str, Any]], data.get("provider", []))
    )
    return Profile(
        person=str(person.get("name", "")),
        administrator=str(fsa.get("administrator", "")),
        plan_year_start=profile_day(fsa, "plan_year_start"),
        plan_year_end=profile_day(fsa, "plan_year_end"),
        runout_days=int(fsa.get("runout_days", 90)),
        fsa_cards=frozenset(str(card) for card in cast(list[Any], fsa.get("card_last4", []))),
        status_senders=frozenset(str(s).lower() for s in cast(list[Any], fsa.get("status_senders", []))),
        providers=providers,
        insurance_payer=str(insurance.get("payer", "")),
        member_id=str(insurance.get("member_id", "")),
    )


def google_auth(home: Home) -> str:
    if not home.profile_path.is_file():
        return "token_file"
    google = cast(dict[str, Any], checked_profile(home.profile_path).get("google", {}))
    return str(google.get("auth", "token_file"))


def gcloud_token() -> str:
    try:
        done = subprocess.run(GCLOUD_TOKEN, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MedbotError(f"NEEDS DAVID: Google login: gcloud is unavailable ({type(error).__name__})") from None
    if done.returncode != 0 or not done.stdout.strip():
        login = f"gcloud auth application-default login --scopes={GOOGLE_SCOPES}"
        raise MedbotError(f"NEEDS DAVID: Google login: run `{login}`")
    return done.stdout.strip()


def metadata_token() -> str:
    request = urllib.request.Request(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return str(json.loads(response.read().decode("utf-8"))["access_token"])
    except (OSError, ValueError, KeyError) as error:
        raise MedbotError(f"NEEDS DAVID: Google login: metadata server unavailable ({type(error).__name__})") from None


def access_token(home: Home, token_file: Path, label: str) -> str:
    if os.environ.get("MEDBOT_GOOGLE_AUTH") == "metadata":
        return metadata_token()
    if token_file.exists():
        return token_file.read_text(encoding="utf-8").strip()
    if google_auth(home) == "gcloud":
        return gcloud_token()
    raise MedbotError(
        f"NEEDS DAVID: {label} login: put an OAuth access token at {token_file} ({token_file.name}), "
        'or set [google] auth = "gcloud" in profile.toml'
    )
