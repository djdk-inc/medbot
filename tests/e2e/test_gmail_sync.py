import base64
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import pytest

from tests.support.medhome import build_home, medbot, ok

BODY = "Provider: Bright Smile Dental\nDate of service: 2026-09-02\nPatient responsibility: $180.00\n"


def encoded(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


MESSAGES: dict[str, dict[str, object]] = {
    "g1": {
        "id": "g1",
        "internalDate": "1758326400000",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": "Insurer <eob@insurer.example.com>"},
                {"name": "Subject", "value": "Your Explanation of Benefits is ready"},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": encoded(BODY)}},
                {"mimeType": "text/html", "body": {"data": encoded("<p>html</p>")}},
            ],
        },
    }
}


class Gmail(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str]]] = []

    def do_GET(self) -> None:
        url = urlparse(self.path)
        Gmail.seen.append((url.path, self.headers.get("Authorization", "")))
        if url.path == "/gmail/v1/users/me/messages":
            assert parse_qs(url.query)["q"]
            self.reply({"messages": [{"id": key} for key in MESSAGES]})
            return
        self.reply(MESSAGES[url.path.rsplit("/", 1)[-1]])

    def reply(self, payload: dict[str, object]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def gmail() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Gmail)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_fr9_gmail_sync_appends_plain_text_messages_once(tmp_path: Path, gmail: str) -> None:
    home = build_home(tmp_path / "home")
    (home / "secrets").mkdir()
    (home / "secrets" / "gmail_token").write_text("synthetic-token\n", encoding="utf-8")
    ok(home, "gmail-sync", "--base-url", gmail)
    ok(home, "gmail-sync", "--base-url", gmail)
    lines = (home / "mail" / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    synced = [json.loads(line) for line in lines if json.loads(line)["id"] == "g1"]
    assert len(synced) == 1
    assert synced[0]["body"] == BODY
    assert synced[0]["from"] == "eob@insurer.example.com"
    assert synced[0]["date"] == "2025-09-20"
    assert all(auth == "Bearer synthetic-token" for _, auth in Gmail.seen)


def test_fr9_gmail_sync_without_a_login_names_the_missing_token(tmp_path: Path, gmail: str) -> None:
    home = build_home(tmp_path / "home")
    result = medbot(home, "gmail-sync", "--base-url", gmail)
    assert result.returncode != 0
    assert "NEEDS DAVID" in result.stderr
    assert "gmail_token" in result.stderr
