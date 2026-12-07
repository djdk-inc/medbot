import base64
import json
import re
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, cast

from medbot.home import Home, MedbotError

ADDRESS = re.compile(r"<([^>]+)>")


def fetch(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return cast(dict[str, Any], json.loads(response.read().decode()))


def plain_text(part: dict[str, Any]) -> str | None:
    if part.get("mimeType") == "text/plain":
        data = str(cast(dict[str, Any], part.get("body", {})).get("data", ""))
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")
    for child in cast(list[dict[str, Any]], part.get("parts", [])):
        found = plain_text(child)
        if found is not None:
            return found
    return None


def to_message(raw: dict[str, Any]) -> dict[str, str]:
    payload = cast(dict[str, Any], raw["payload"])
    headers = {str(h["name"]).lower(): str(h["value"]) for h in cast(list[dict[str, Any]], payload["headers"])}
    sender = headers.get("from", "")
    address = ADDRESS.search(sender)
    received = datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=UTC).date()
    return {
        "id": str(raw["id"]),
        "date": received.isoformat(),
        "from": (address.group(1) if address else sender).strip().lower(),
        "subject": headers.get("subject", ""),
        "body": plain_text(payload) or "",
    }


def sync(home: Home, base_url: str, query: str) -> int:
    if not home.gmail_token.exists():
        raise MedbotError(f"NEEDS DAVID: Gmail login: put an OAuth access token at {home.gmail_token} (gmail_token)")
    token = home.gmail_token.read_text(encoding="utf-8").strip()
    known: set[str] = set()
    if home.mail.exists():
        known = {json.loads(line)["id"] for line in home.mail.read_text(encoding="utf-8").splitlines() if line.strip()}
    root = base_url.rstrip("/") + "/gmail/v1/users/me/messages"
    ids: list[str] = []
    page = ""
    while True:
        params = {"q": query, "maxResults": "500", **({"pageToken": page} if page else {})}
        listing = fetch(f"{root}?{urllib.parse.urlencode(params)}", token)
        ids += [str(m["id"]) for m in cast(list[dict[str, Any]], listing.get("messages", []))]
        page = str(listing.get("nextPageToken", ""))
        if not page:
            break
    new = [to_message(fetch(f"{root}/{mid}?format=full", token)) for mid in ids if mid not in known]
    home.mail.parent.mkdir(parents=True, exist_ok=True)
    with home.mail.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(message) + "\n" for message in new))
    return len(new)
