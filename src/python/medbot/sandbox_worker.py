import importlib
import io
import json
import os
import socket
import sys
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast

MAX_HOPS = 5
MAX_TEXT = 200_000
MAX_BODY = 2_000_000
IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*", b"GIF8", b"BM")


def install_guard(proxy: tuple[str, int] | None) -> None:
    original = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> None:
        if proxy is None or tuple(address)[:2] != proxy:
            raise PermissionError(f"sandbox refuses connect to {address}")
        original(self, address)

    def guarded_ex(self: socket.socket, address: Any) -> int:
        guarded(self, address)
        return 0

    socket.socket.connect = guarded
    socket.socket.connect_ex = guarded_ex


def proxy_address() -> tuple[str, int] | None:
    value = os.environ.get("HTTP_PROXY", "")
    if not value:
        return None
    parsed = urllib.parse.urlsplit(value)
    return (parsed.hostname or "", parsed.port or 80)


def is_image(data: bytes) -> bool:
    return data.startswith(IMAGE_MAGIC) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def ocr(data: bytes) -> str:
    import numpy
    from PIL import Image

    image = Image.open(io.BytesIO(data)).convert("RGB")
    found = cast(list[Any] | None, importlib.import_module("rapidocr_onnxruntime").RapidOCR()(numpy.array(image))[0])
    return "\n".join(str(line[1]) for line in found or [])


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    pages: list[str] = []
    for page in PdfReader(io.BytesIO(data)).pages:
        text = (page.extract_text() or "").strip()
        if not text:
            text = "\n".join(ocr(image.data) for image in page.images).strip()
        pages.append(text)
    return "\n".join(page for page in pages if page)


def attachment_text(data: bytes) -> str:
    if data.lstrip()[:5] == b"%PDF-" or b"%PDF-" in data[:1024]:
        return pdf_text(data)
    if is_image(data):
        return ocr(data)
    return ""


def read_attachment(name: str, data: bytes) -> dict[str, Any]:
    try:
        text = attachment_text(data).strip()
    except Exception:
        text = ""
    if not text:
        return {"ok": False, "error": "unreadable", "name": name}
    return {"ok": True, "kind": "attachment", "name": name, "text": text}


class Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self.chunks: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.stack:
            while self.stack.pop() != tag:
                pass

    def handle_data(self, data: str) -> None:
        if "script" in self.stack or "style" in self.stack:
            return
        if "title" in self.stack:
            self.title += data
        elif data.strip():
            self.chunks.append(data.strip())


def strip_html(markup: str) -> tuple[str, str]:
    parser = Stripper()
    parser.feed(markup)
    return " ".join(parser.title.split()), " ".join(parser.chunks)[:MAX_TEXT]


class Refused(Exception):
    def __init__(self, host: str) -> None:
        super().__init__(host)
        self.host = host


def fetch_once(url: str, proxy: tuple[str, int]) -> tuple[int, dict[str, str], bytes]:
    import http.client

    parts = urllib.parse.urlsplit(url)
    host = parts.netloc
    if parts.scheme == "https":
        connection = http.client.HTTPSConnection(proxy[0], proxy[1], timeout=30)
        connection.set_tunnel(parts.hostname or "", parts.port or 443)
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    else:
        connection = http.client.HTTPConnection(proxy[0], proxy[1], timeout=30)
        path = url
    try:
        connection.request("GET", path, headers={"Host": host, "User-Agent": "medbot-sandbox"})
        response = connection.getresponse()
    except OSError as error:
        if "Tunnel connection failed: 403" in str(error):
            raise Refused(host) from error
        raise
    headers = {key.lower(): value for key, value in response.getheaders()}
    if response.status == 403 and "x-sandbox-refused" in headers:
        raise Refused(headers["x-sandbox-refused"])
    body = response.read(MAX_BODY)
    connection.close()
    return response.status, headers, body


def read_link(url: str) -> dict[str, Any]:
    proxy = proxy_address()
    site = urllib.parse.urlsplit(url).netloc
    if proxy is None:
        return {"ok": False, "error": "fetch_failed", "site": site}
    current = url
    try:
        for _ in range(MAX_HOPS + 1):
            status, headers, body = fetch_once(current, proxy)
            if status in (301, 302, 303, 307, 308) and "location" in headers:
                current = urllib.parse.urljoin(current, headers["location"])
                continue
            title, text = strip_html(body.decode("utf-8", errors="replace"))
            return {"ok": True, "site": site, "status": status, "title": title, "text": text}
        return {"ok": False, "error": "fetch_failed", "site": site, "detail": "too many redirects"}
    except Refused as refused:
        return {"ok": False, "error": "host_refused", "host": refused.host, "site": site}
    except Exception as error:
        return {"ok": False, "error": "fetch_failed", "site": site, "detail": type(error).__name__}


def main() -> None:
    job = cast(dict[str, Any], json.loads(Path("job.json").read_text(encoding="utf-8")))
    install_guard(proxy_address())
    out = sys.stdout
    sys.stdout = sys.stderr
    if job["kind"] == "attachment":
        result = read_attachment(str(job["name"]), Path(str(job["payload"])).read_bytes())
    else:
        result = read_link(str(job["url"]))
    out.write(json.dumps(result) + "\n")
    out.flush()


if __name__ == "__main__":
    main()
