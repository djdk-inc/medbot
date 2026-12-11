import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol

import typer

from medbot.directory import Directory, Network, PublicDirectory, RecordedDirectory, norm
from medbot.effects import emit, read_jsonl
from medbot.home import MedbotError

Offers = Literal["offers", "does_not_offer", "unknown"]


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
        return SiteFinding("offers" if norm(service) in norm(page) else "does_not_offer", self.url)


def plan_directory(plan: Path) -> str:
    try:
        return str(json.loads(plan.read_text(encoding="utf-8"))["directory_url"])
    except (OSError, ValueError, KeyError) as error:
        raise MedbotError(f"plan {plan} has no readable directory_url") from error


def check(sites: Sites, directory: Directory, directory_url: str, provider: str, service: str) -> dict[str, str]:
    found = sites.find(provider, service)
    network: Network = directory.network(directory_url, provider)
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
