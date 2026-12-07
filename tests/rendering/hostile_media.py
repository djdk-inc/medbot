import base64
import http.server
import json
import os
import threading
import urllib.parse
from pathlib import Path
from typing import Any

GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
LISTING = ["present.gif", "flaky.gif", "dead.gif", "zero.gif", "absent.gif"]


def huge_text() -> str:
    line = "the quick brown fox jumps over the lazy dog 0123456789 " * 20
    parts = [f"paragraph {index}: {line}" for index in range(400)]
    parts.append("END-OF-HUGE-TEXT-MARKER")
    return "\n".join(parts)


class HostileMedia:
    def __init__(self) -> None:
        staging = Path(os.environ.get("TMPDIR", str(Path.cwd() / "work" / "test-tmp" / "unstaged")))
        self.media_dir = staging / "hostile-media"
        self.media_dir.mkdir(parents=True, exist_ok=True)
        (self.media_dir / "present.gif").write_bytes(GIF)
        (self.media_dir / "flaky.gif").write_bytes(GIF)
        (self.media_dir / "zero.gif").write_bytes(b"")
        (self.media_dir / "huge.txt").write_text(huge_text(), encoding="utf-8")
        self.counts: dict[str, int] = {}
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        port = int(self.server.server_address[1])
        return f"http://127.0.0.1:{port}"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def hits(self, name: str) -> int:
        return self.counts.get(name, 0)

    def _handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        media = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                media.serve(self)

            def log_message(self, format: str, *args: Any) -> None:
                return None

        return Handler

    def serve(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        path = urllib.parse.urlparse(handler.path).path
        if path == "/listing.json":
            self._respond(handler, 200, json.dumps(LISTING).encode(), "application/json")
            return
        if path.startswith("/media/"):
            name = path.removeprefix("/media/")
            if not name or "/" in name or name == "..":
                self._respond(handler, 404, b"absent", "text/plain")
                return
            hits = self.counts.get(name, 0) + 1
            self.counts[name] = hits
            if name == "dead.gif":
                self._respond(handler, 500, b"dead", "text/plain")
                return
            if name == "flaky.gif" and hits <= 2:
                self._respond(handler, 500, b"flaky", "text/plain")
                return
            file = self.media_dir / name
            if not file.is_file():
                self._respond(handler, 404, b"absent", "text/plain")
                return
            body = file.read_bytes()
            kind = "text/plain" if name.endswith(".txt") else "image/gif"
            self._respond(handler, 200, body, kind)
            return
        self._respond(handler, 404, b"unknown", "text/plain")

    def _respond(
        self, handler: http.server.BaseHTTPRequestHandler, status: int, body: bytes, content_type: str
    ) -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
