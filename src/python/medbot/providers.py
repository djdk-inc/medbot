import html
import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol

import typer

from medbot.directory import Directory, Network, PublicDirectory, RecordedDirectory, norm
from medbot.effects import emit, read_jsonl
from medbot.home import MedbotError

Offers = Literal["offers", "does_not_offer", "unknown", "unclear"]

NEGATIONS = (
    "not offer",
    "do not",
    "don't",
    "does not",
    "no longer",
    "not available",
    "not provide",
    "isn't",
    "is not",
    "unavailable",
    "discontinued",
    "can't",
    "cannot",
    "never",
)
HEDGES = (
    "may",
    "might",
    "whether",
    "inquire",
    "could",
    "possibly",
    "planned",
    "considering",
    "ask whether",
    "ask if",
    "call to ask",
    "check with",
    "contact us to",
    "coming soon",
    "not sure",
    "some locations",
)
SERVICES_LIST = re.compile(r"\bservices\s*:")


def says(mention: str, phrases: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", mention) for phrase in phrases)


def starts_with_no(mention: str, wanted: str) -> bool:
    return mention.startswith(f"no {wanted}")


def classify(page: str, service: str) -> Offers:
    stripped = re.sub(r"<(script|style)\b.*?</\1\s*>|<head\b.*?</head\s*>", " ", page, flags=re.DOTALL | re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]*>", " ", stripped)).replace("\xa0", " ").replace("\u2019", "'").lower()
    wanted = norm(service)
    mentions = [norm(sentence) for sentence in re.findall(r"[^.!?;\n]+[.!?;]?", text) if wanted in norm(sentence)]
    if any(says(m, NEGATIONS) or starts_with_no(m, wanted) for m in mentions):
        return "does_not_offer"
    if any(m.endswith("?") or says(m, HEDGES) for m in mentions):
        return "unclear"
    if mentions:
        return "offers"
    return "does_not_offer" if SERVICES_LIST.search(norm(text)) else "unclear"


@dataclass(frozen=True)
class SiteFinding:
    offers: Offers
    source: str


class Sites(Protocol):
    def find(self, provider: str, service: str) -> SiteFinding: ...


@dataclass(frozen=True)
class RecordedSites:
    path: Path
    fallback: str

    def find(self, provider: str, service: str) -> SiteFinding:
        for row in read_jsonl(self.path):
            if norm(str(row.get("provider", ""))) == norm(provider):
                services = {norm(str(s)) for s in row.get("services", [])}
                return SiteFinding("offers" if norm(service) in services else "does_not_offer", str(row["url"]))
        return SiteFinding("unknown", self.fallback)


@dataclass(frozen=True)
class PublicSite:
    url: str | None

    def find(self, provider: str, service: str) -> SiteFinding:
        del provider
        if not self.url:
            return SiteFinding("unknown", "no site url given")
        with urllib.request.urlopen(self.url, timeout=30) as response:
            page = response.read().decode("utf-8", errors="replace")
        return SiteFinding(classify(page, service), self.url)


def plan_directory(plan: Path) -> str:
    try:
        return str(json.loads(plan.read_text(encoding="utf-8"))["directory_url"])
    except (OSError, ValueError, KeyError) as error:
        raise MedbotError(f"plan {plan} has no readable directory_url") from error


def check(sites: Sites, directory: Directory, directory_url: str, provider: str, service: str) -> dict[str, str]:
    found = sites.find(provider, service)
    network: Network = directory.network(directory_url, provider)
    if found.offers == "unclear":
        return {
            "offers": "skipped",
            "skipped": "unclear",
            "offers_source": found.source,
            "network": network,
            "network_source": directory_url,
        }
    return {
        "offers": found.offers,
        "offers_source": found.source,
        "network": network,
        "network_source": directory_url,
    }


def register(app: typer.Typer) -> None:
    @app.command("provider-check")
    def provider_check(
        provider: Annotated[str, typer.Option()],
        service: Annotated[str, typer.Option()],
        plan: Annotated[Path, typer.Option()],
        sources: Annotated[Path | None, typer.Option()] = None,
        site_url: Annotated[str | None, typer.Option()] = None,
    ) -> None:
        directory_url = plan_directory(plan)
        if sources is None:
            sites: Sites = PublicSite(site_url)
            directory: Directory = PublicDirectory()
        else:
            sites = RecordedSites(sources / "sites.jsonl", str(sources))
            directory = RecordedDirectory(sources / "directory.jsonl")
        try:
            emit(check(sites, directory, directory_url, provider, service))
        except OSError as error:
            emit({"result": "Failed", "expected": "provider pages readable", "actual": type(error).__name__})
