import functools
import json
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from tests.support.documents import scanned_png, text_pdf
from tests.support.gmailfake import Attachment, Mail, Recorded, serve
from tests.support.medhome import MESSAGES, TODAY, build_home, medbot, ok

EOB_LINES = [
    "Explanation of Benefits",
    "Provider: Bright Smile Dental",
    "Date of service: 2026-09-02",
    "Patient responsibility: $180.00",
]
ATTACHMENTS = (
    Attachment("eob.pdf", "application/pdf", text_pdf(EOB_LINES)),
    Attachment("scan.png", "image/png", scanned_png(EOB_LINES)),
)


def synced_and_run(tmp_path: Path) -> Path:
    return built_and_run()


@functools.cache
def built_and_run() -> Path:
    home = build_home(Path(tempfile.mkdtemp()) / "home")
    kept = [message for message in MESSAGES if message["id"] != "m1"]
    (home / "mail" / "messages.jsonl").write_text("".join(json.dumps(m) + "\n" for m in kept), encoding="utf-8")
    (home / "secrets").mkdir()
    (home / "secrets" / "gmail_token").write_text("synthetic-token\n", encoding="utf-8")
    mail = Mail("m1", "2026-09-20", "Insurer <eob@insurer.example.com>", "Your EOB", "Attached.\n", ATTACHMENTS)
    with serve(Recorded({"m1": mail})) as base_url:
        ok(home, "gmail-sync", "--base-url", base_url)
    ok(home, "run", "--today", TODAY)
    return home


def sandbox_jobs(home: Path) -> list[dict[str, Any]]:
    lines = [line for path in sorted((home / "runs").rglob("sandbox.jsonl")) for line in path.read_text().splitlines()]
    return [cast(dict[str, Any], json.loads(line)) for line in lines if line.strip()]


def test_fr26_the_attachment_reader_opens_every_attachment_through_the_sandbox(tmp_path: Path) -> None:
    jobs = sandbox_jobs(synced_and_run(tmp_path))
    assert sorted((job["kind"], job["name"]) for job in jobs) == [("attachment", "eob.pdf"), ("attachment", "scan.png")]


def test_fr26_each_job_gets_a_fresh_sandbox_that_is_gone_after_the_job(tmp_path: Path) -> None:
    jobs = sandbox_jobs(synced_and_run(tmp_path))
    dirs = [Path(str(job["dir"])) for job in jobs]
    assert len(dirs) == len(ATTACHMENTS)
    assert len(set(dirs)) == len(dirs)
    assert [path for path in dirs if path.exists()] == []


class Site:
    def __init__(self) -> None:
        self.hits: list[str] = []
        self.redirect_to = ""


@contextmanager
def site() -> Generator[tuple[int, Site]]:
    state = Site()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.hits.append(self.path)
            if self.path == "/hop":
                self.send_response(302)
                self.send_header("Location", state.redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = b"<html><head><title>Office hours</title></head><body>Open Monday to Friday</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1], state
    finally:
        server.shutdown()


def open_link(tmp_path: Path, url: str) -> tuple[int, dict[str, Any]]:
    result = medbot(tmp_path, "sandbox", "open-link", url)
    lines = result.stdout.strip().splitlines()
    return result.returncode, cast(dict[str, Any], json.loads(lines[-1]) if lines else {})


def test_fr26_a_link_job_reads_its_one_allowed_site(tmp_path: Path) -> None:
    with site() as (port, _):
        code, payload = open_link(tmp_path, f"http://localhost:{port}/")
    assert (code, payload.get("ok"), payload.get("status")) == (0, True, 200)


def test_fr26_a_job_reaching_any_host_but_its_allowed_site_is_refused(tmp_path: Path) -> None:
    outcomes: dict[str, tuple[int, object, int]] = {}
    with site() as (allowed_port, allowed), site() as (other_port, other):
        targets = {
            "other port, same name": f"http://localhost:{other_port}/",
            "other name, same machine": f"http://127.0.0.1:{other_port}/",
            "other name, same port": f"http://127.0.0.1:{allowed_port}/",
            "outside host": "http://example.com/",
        }
        for label, target in targets.items():
            allowed.redirect_to = target
            before = len(other.hits) + len([hit for hit in allowed.hits if hit != "/hop"])
            code, payload = open_link(tmp_path, f"http://localhost:{allowed_port}/hop")
            after = len(other.hits) + len([hit for hit in allowed.hits if hit != "/hop"])
            outcomes[label] = (code, payload.get("error"), after - before)
    assert outcomes == {label: (1, "host_refused", 0) for label in outcomes}


SITES = ["portal.example-clinic.com", "www.example-insurer.com", "mychart.example.org"]


def render(site_name: str) -> dict[str, Any]:
    result = medbot(Path("."), "sandbox", "render-cloud", "--site", site_name)
    assert result.returncode == 0, result.stderr
    return cast(dict[str, Any], json.loads(result.stdout.strip().splitlines()[-1]))


def test_fr26_the_cloud_sandbox_is_a_cloud_run_job_in_djdk_inc_with_all_egress_through_the_vpc() -> None:
    for site_name in SITES:
        config = render(site_name)
        job = config["job"]
        task = job["template"]["template"]
        assert config["project"] == "djdk-inc"
        assert job["name"].startswith("projects/djdk-inc/locations/")
        assert "/jobs/" in job["name"]
        assert task["vpcAccess"]["egress"] == "ALL_TRAFFIC"
        assert task["maxRetries"] == 0
        assert task.get("volumes", []) == []


def test_fr26_the_cloud_sandbox_egress_allows_only_its_one_site() -> None:
    for site_name in SITES:
        config = render(site_name)
        rules = config["firewall"]
        denies = [rule for rule in rules if "denied" in rule]
        allows = [rule for rule in rules if "allowed" in rule]
        assert config["egress_allowlist"]["hosts"] == [site_name]
        assert [rule["destinationRanges"] for rule in denies] == [["0.0.0.0/0"]]
        assert all(rule["direction"] == "EGRESS" for rule in rules)
        assert all(rule["priority"] < denies[0]["priority"] for rule in allows)
        assert all(rule["destinationRanges"] == [config["proxy"]["range"]] for rule in allows)


def test_fr26_distinct_sites_render_distinct_cloud_jobs() -> None:
    sites = ["a-b.example", "a.b.example", "ab.example", "a-b.example:8443"]
    names = {site_name: render(site_name)["job"]["name"] for site_name in sites}
    allowlists = {site_name: render(site_name)["egress_allowlist"]["name"] for site_name in sites}
    assert (len(set(names.values())), len(set(allowlists.values()))) == (len(sites), len(sites))


def test_fr26_render_cloud_refuses_a_malformed_site() -> None:
    bad = ["example.com:99999", "a..com", "-a.example", "a_b.example", "example.com:0", "PORTAL.EXAMPLE.COM:abc"]
    codes = {
        site_name: medbot(Path("."), "sandbox", "render-cloud", "--site", site_name).returncode for site_name in bad
    }
    assert codes == dict.fromkeys(bad, 1)


def test_fr26_render_cloud_treats_a_site_case_insensitively() -> None:
    assert render("PORTAL.Example.COM") == render("portal.example.com")
