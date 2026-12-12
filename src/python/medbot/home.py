import os
import subprocess
import tomllib
from dataclasses import dataclass
from datetime import date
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
GCLOUD_TOKEN = ("gcloud", "auth", "application-default", "print-access-token")


class MedbotError(Exception):
    pass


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


def read_toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def config() -> dict[str, Any]:
    merged = read_toml(DEFAULT_CONFIG)
    if USER_CONFIG.exists():
        merged.update(read_toml(USER_CONFIG))
    return merged


def home_root() -> Path:
    return Path(os.environ.get("MEDBOT_HOME") or str(config()["data_home"])).expanduser()


def resolve_home() -> Home:
    root = home_root()
    if not (root / "profile.toml").is_file():
        raise MedbotError(f"data home {root} has no profile.toml; set MEDBOT_HOME or data_home in {USER_CONFIG}")
    return Home(root)


def load_profile(home: Home) -> Profile:
    data = read_toml(home.profile_path)
    person = cast(dict[str, Any], data.get("person", {}))
    fsa = cast(dict[str, Any], data["fsa"])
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
        plan_year_start=date.fromisoformat(str(fsa["plan_year_start"])),
        plan_year_end=date.fromisoformat(str(fsa["plan_year_end"])),
        runout_days=int(fsa.get("runout_days", 90)),
        fsa_cards=frozenset(str(card) for card in cast(list[Any], fsa.get("card_last4", []))),
        status_senders=frozenset(str(s).lower() for s in cast(list[Any], fsa.get("status_senders", []))),
        providers=providers,
    )


def google_auth(home: Home) -> str:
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


def access_token(home: Home, token_file: Path, label: str) -> str:
    if token_file.exists():
        return token_file.read_text(encoding="utf-8").strip()
    if google_auth(home) == "gcloud":
        return gcloud_token()
    raise MedbotError(
        f"NEEDS DAVID: {label} login: put an OAuth access token at {token_file} ({token_file.name}), "
        'or set [google] auth = "gcloud" in profile.toml'
    )
