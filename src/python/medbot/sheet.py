import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from medbot import readonly
from medbot.home import USER_CONFIG, MedbotError, access_token, config, resolve_home

VALUES = "https://sheets.googleapis.com/v4/spreadsheets"


class SheetStore(Protocol):
    def rows(self, tab: str) -> list[list[str]]: ...

    def append(self, tab: str, row: list[str]) -> None: ...


@dataclass(frozen=True)
class RecordedSheet:
    path: Path

    def load(self) -> dict[str, list[list[str]]]:
        data = cast(dict[str, dict[str, list[list[str]]]], json.loads(self.path.read_text(encoding="utf-8")))
        return data.get("tabs", {})

    def rows(self, tab: str) -> list[list[str]]:
        return self.load().get(tab, [])

    def append(self, tab: str, row: list[str]) -> None:
        if not readonly.allow("sheet_row", f"{self.path} {tab}"):
            return
        tabs = self.load()
        tabs[tab] = [*tabs.get(tab, []), row]
        self.path.write_text(json.dumps({"tabs": tabs}) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class LiveSheet:
    token: str
    sheet_id: str

    def call(self, method: str, url: str, body: dict[str, object] | None = None) -> dict[str, object]:
        if not self.sheet_id:
            raise MedbotError(f"NEEDS DAVID: history sheet: set history_sheet_id in {USER_CONFIG} to the sheet's id")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return cast(dict[str, object], json.loads(response.read().decode("utf-8") or "{}"))

    def range_url(self, tab: str, suffix: str) -> str:
        target = urllib.parse.quote(f"{tab}!A:D", safe="")
        return f"{VALUES}/{urllib.parse.quote(self.sheet_id, safe='')}/values/{target}{suffix}"

    def rows(self, tab: str) -> list[list[str]]:
        listing = self.call("GET", self.range_url(tab, ""))
        return [[str(cell) for cell in row] for row in cast(list[list[object]], listing.get("values", []))]

    def append(self, tab: str, row: list[str]) -> None:
        if not readonly.allow("sheet_row", tab):
            return
        query = urllib.parse.urlencode({"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"})
        self.call("POST", self.range_url(tab, f":append?{query}"), {"values": [row]})


def open_sheet(path: Path | None) -> SheetStore:
    if path is not None:
        return RecordedSheet(path)
    home = resolve_home()
    token = access_token(home, home.google_token, "Google")
    return LiveSheet(token, str(config().get("history_sheet_id", "")))
