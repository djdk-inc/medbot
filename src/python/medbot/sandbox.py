import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer

from medbot import readonly, sandbox_cloud
from medbot.effects import emit
from medbot.home import MedbotError

SOURCE_ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_SECONDS = 240
PIPE_CHUNK = 65536

Kind = Literal["attachment", "link", "portal"]


@dataclass(frozen=True)
class Job:
    kind: Kind
    name: str
    site: str = ""
    payload: bytes = b""
    url: str = ""


@dataclass(frozen=True)
class JobRun:
    result: dict[str, Any]
    dir: Path
    destroyed: bool


def split_site(site: str, default_port: int) -> tuple[str, int]:
    host, _, port = site.rpartition(":")
    if not host or not port.isdigit():
        return site.lower(), default_port
    return host.lower(), int(port)


def permits(site: str, host: str, port: int, default_port: int) -> bool:
    return bool(site) and split_site(site, default_port) == (host.lower(), port)


class Proxy:
    def __init__(self, site: str) -> None:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def refuse(self, host: str) -> None:
                self.send_response(403)
                self.send_header("X-Sandbox-Refused", host)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                parts = urllib.parse.urlsplit(self.path)
                port = parts.port or 80
                host = parts.hostname or ""
                if parts.scheme != "http" or not permits(owner.site, host, port, 80):
                    self.refuse(f"{host}:{port}")
                    return
                upstream = socket.create_connection((host, port), timeout=30)
                with upstream:
                    target = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
                    request = f"GET {target} HTTP/1.1\r\nHost: {parts.netloc}\r\nConnection: close\r\n\r\n"
                    upstream.sendall(request.encode())
                    while chunk := upstream.recv(PIPE_CHUNK):
                        self.wfile.write(chunk)
                self.close_connection = True

            def do_CONNECT(self) -> None:
                host, _, port_text = self.path.rpartition(":")
                port = int(port_text) if port_text.isdigit() else 443
                if not permits(owner.site, host, port, 443):
                    self.refuse(f"{host}:{port}")
                    return
                upstream = socket.create_connection((host, port), timeout=30)
                with upstream:
                    self.send_response(200, "Connection Established")
                    self.end_headers()
                    sockets = [self.connection, upstream]
                    while True:
                        ready, _, _ = select.select(sockets, [], [], 30)
                        if not ready:
                            break
                        done = False
                        for source in ready:
                            data = source.recv(PIPE_CHUNK)
                            if not data:
                                done = True
                                break
                            (upstream if source is self.connection else self.connection).sendall(data)
                        if done:
                            break
                self.close_connection = True

        self.site = site
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def environment(work: Path, proxy: Proxy | None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(SOURCE_ROOT),
        "HOME": str(work),
        "TMPDIR": str(work),
    }
    if proxy is not None:
        env |= {"HTTP_PROXY": proxy.url, "HTTPS_PROXY": proxy.url}
    return env


def spawn(work: Path, proxy: Proxy | None) -> dict[str, Any]:
    try:
        done = subprocess.run(
            [sys.executable, "-m", "medbot.sandbox_worker"],
            cwd=work,
            env=environment(work, proxy),
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        lines = [line for line in done.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
        parsed = json.loads(lines[-1])
        if isinstance(parsed, dict):
            return cast(dict[str, Any], parsed)
    except (subprocess.TimeoutExpired, ValueError, IndexError, OSError):
        pass
    return {"ok": False, "error": "unreadable" if proxy is None else "fetch_failed"}


def execute(job: Job, log: Path | None) -> JobRun:
    work = Path(tempfile.mkdtemp(prefix="medbot-sandbox-"))
    proxy = Proxy(job.site) if job.kind != "attachment" else None
    try:
        (work / "payload.bin").write_bytes(job.payload)
        spec = {"kind": job.kind, "name": job.name, "url": job.url, "payload": "payload.bin"}
        (work / "job.json").write_text(json.dumps(spec), encoding="utf-8")
        if proxy is not None:
            proxy.start()
        result = spawn(work, proxy)
        if job.kind == "attachment":
            result.setdefault("name", job.name)
    finally:
        if proxy is not None:
            proxy.stop()
        shutil.rmtree(work, ignore_errors=True)
    destroyed = not work.exists()
    if log is not None and readonly.allow("sandbox_log", str(log)):
        record = {
            "job_id": uuid.uuid4().hex,
            "kind": job.kind,
            "name": job.name,
            "site": job.site,
            "dir": str(work),
            "destroyed": destroyed,
        }
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    return JobRun(result, work, destroyed)


def open_untrusted(job: Job, log: Path | None) -> dict[str, Any]:
    return execute(job, log).result


def register(app: typer.Typer) -> None:
    sandbox = typer.Typer(add_completion=False, no_args_is_help=True)

    @sandbox.command("open-link")
    def open_link(url: str) -> None:
        site = urllib.parse.urlsplit(url).netloc
        if not site:
            raise MedbotError(f"not a url: {url}")
        run = execute(Job(kind="link", name=url, site=site, url=url), None)
        emit({**run.result, "job": {"dir": str(run.dir), "destroyed": run.destroyed}})
        if not run.result.get("ok"):
            raise typer.Exit(1)

    @sandbox.command("read")
    def read(file: Path) -> None:
        if not file.is_file():
            raise MedbotError(f"no such file: {file}")
        run = execute(Job(kind="attachment", name=file.name, payload=file.read_bytes()), None)
        emit({**run.result, "job": {"dir": str(run.dir), "destroyed": run.destroyed}})
        if not run.result.get("ok"):
            raise typer.Exit(1)

    @sandbox.command("render-cloud")
    def render_cloud(site: Annotated[str, typer.Option()]) -> None:
        emit(sandbox_cloud.render(site))

    app.add_typer(sandbox, name="sandbox")
