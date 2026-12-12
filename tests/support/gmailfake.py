import base64
import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

ROOT_PATH = "/gmail/v1/users/me/messages"


def encoded(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@dataclass(frozen=True)
class Attachment:
    name: str
    mime_type: str
    data: bytes


@dataclass(frozen=True)
class Mail:
    id: str
    day: str
    sender: str
    subject: str
    body: str
    attachments: tuple[Attachment, ...] = ()

    def recorded(self) -> dict[str, Any]:
        millis = int(datetime.combine(date.fromisoformat(self.day), datetime.min.time(), UTC).timestamp() * 1000)
        parts: list[dict[str, Any]] = [{"mimeType": "text/plain", "body": {"data": encoded(self.body.encode())}}]
        for index, attachment in enumerate(self.attachments):
            parts.append(
                {
                    "mimeType": attachment.mime_type,
                    "filename": attachment.name,
                    "body": {"attachmentId": f"{self.id}-a{index}", "size": len(attachment.data)},
                }
            )
        return {
            "id": self.id,
            "internalDate": str(millis),
            "payload": {
                "mimeType": "multipart/mixed",
                "headers": [{"name": "From", "value": self.sender}, {"name": "Subject", "value": self.subject}],
                "parts": parts,
            },
        }


@dataclass
class Recorded:
    mails: dict[str, Mail]
    requests: list[tuple[str, str]] = field(default_factory=lambda: [])

    def attachment(self, message_id: str, attachment_id: str) -> dict[str, Any]:
        mail = self.mails[message_id]
        index = int(attachment_id.rsplit("-a", 1)[1])
        data = mail.attachments[index].data
        return {"attachmentId": attachment_id, "size": len(data), "data": encoded(data)}

    def answer(self, path: str) -> dict[str, Any]:
        if path == ROOT_PATH:
            return {"messages": [{"id": key} for key in self.mails]}
        rest = path.removeprefix(ROOT_PATH + "/").split("/")
        if len(rest) == 3 and rest[1] == "attachments":
            return self.attachment(rest[0], rest[2])
        return self.mails[rest[0]].recorded()


@contextmanager
def serve(recorded: Recorded) -> Generator[str]:
    class Handler(BaseHTTPRequestHandler):
        def handle_any(self) -> None:
            path = urlparse(self.path).path
            recorded.requests.append((self.command, path))
            if self.command != "GET":
                self.send_response(405)
                self.end_headers()
                return
            data = json.dumps(recorded.answer(path)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = handle_any
        do_POST = handle_any
        do_PUT = handle_any
        do_DELETE = handle_any
        do_PATCH = handle_any

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
