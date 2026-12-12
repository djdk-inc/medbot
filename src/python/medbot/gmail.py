import base64
import json
import re
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, cast

from medbot import readonly
from medbot.home import Home, access_token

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


def attachment_parts(part: dict[str, Any]) -> list[dict[str, Any]]:
    body = cast(dict[str, Any], part.get("body", {}))
    found = [part] if part.get("filename") and body.get("attachmentId") else []
    for child in cast(list[dict[str, Any]], part.get("parts", [])):
        found += attachment_parts(child)
    return found


def safe_name(name: str, taken: set[str]) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name.strip().lstrip(".") or "attachment"
    chosen = base
    counter = 1
    while chosen in taken:
        counter += 1
        chosen = f"{counter}-{base}"
    taken.add(chosen)
    return chosen


def save_attachments(home: Home, root: str, token: str, raw: dict[str, Any]) -> list[dict[str, str]]:
    message_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(raw["id"]))
    taken: set[str] = set()
    saved: list[dict[str, str]] = []
    for part in attachment_parts(cast(dict[str, Any], raw["payload"])):
        body = cast(dict[str, Any], part["body"])
        fetched = fetch(f"{root}/{raw['id']}/attachments/{body['attachmentId']}", token)
        data = str(fetched.get("data", ""))
        content = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        name = safe_name(str(part["filename"]), taken)
        relative = f"attachments/{message_id}/{name}"
        target = home.mail.parent / relative
        if readonly.allow("mail_attachment", str(target)):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        saved.append({"name": name, "mime_type": str(part.get("mimeType", "")), "path": relative})
    return saved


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
    token = access_token(home, home.gmail_token, "Gmail")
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
    new: list[dict[str, Any]] = []
    for mid in ids:
        if mid in known:
            continue
        raw = fetch(f"{root}/{mid}?format=full", token)
        message: dict[str, Any] = dict(to_message(raw))
        attachments = save_attachments(home, root, token, raw)
        if attachments:
            message["attachments"] = attachments
        new.append(message)
    if not readonly.allow("mail_append", str(home.mail)):
        return len(new)
    home.mail.parent.mkdir(parents=True, exist_ok=True)
    with home.mail.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(message) + "\n" for message in new))
    return len(new)
