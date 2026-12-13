import json
import os
import re
import subprocess
import tomllib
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


class MedbotError(Exception):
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


def profile_day(fsa: dict[str, Any], key: str) -> date:
    if key not in fsa:
        raise MedbotError(
            f"NEEDS DAVID: profile.toml: [fsa] is missing {key}; fill it in from docs/profile.example.toml"
        )
    found = iso_day(str(fsa[key]))
    if found is None:
        raise MedbotError(f"profile.toml: [fsa] {key} must be YYYY-MM-DD, got {str(fsa[key])!r}")
    return found


def load_profile(home: Home) -> Profile:
    data = read_toml(home.profile_path)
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
    google = cast(dict[str, Any], read_toml(home.profile_path).get("google", {}))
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
    import urllib.request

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
