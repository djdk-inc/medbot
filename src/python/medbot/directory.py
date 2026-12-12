import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from medbot.effects import read_jsonl

Network = Literal["in_network", "out_of_network", "unknown"]


def norm(name: str) -> str:
    return " ".join(name.lower().split())


class Directory(Protocol):
    def network(self, directory_url: str, provider: str) -> Network: ...


def pick(rows: list[dict[str, Any]], directory_url: str, provider: str) -> Network:
    for row in rows:
        same_directory = str(row.get("directory_url", directory_url)) == directory_url
        if same_directory and norm(str(row.get("provider", ""))) == norm(provider):
            if row.get("network") == "in_network":
                return "in_network"
            if row.get("network") == "out_of_network":
                return "out_of_network"
    return "unknown"


@dataclass(frozen=True)
class RecordedDirectory:
    path: Path

    def network(self, directory_url: str, provider: str) -> Network:
        return pick(read_jsonl(self.path), directory_url, provider)


@dataclass(frozen=True)
class PublicDirectory:
    def network(self, directory_url: str, provider: str) -> Network:
        request = urllib.request.Request(directory_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            return "unknown"
        rows = cast(list[dict[str, Any]], body if isinstance(body, list) else body.get("providers", []))
        return pick(rows, directory_url, provider)
