import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from medbot import effects, live, readonly
from medbot.cli import app
from typer.testing import CliRunner

from tests.support.medhome import ROOT, build_home
from tests.support.medrun import run_medbot

DAY = "2026-12-12"
READ_SOURCES = {"FR-9", "FR-11", "FR-12", "FR-13", "FR-14", "FR-15", "FR-16"}
CALENDAR = {"events": [{"id": "ev-1", "summary": "Physical", "start": {"dateTime": "2026-12-01T09:00:00-08:00"}}]}
SHEET: dict[str, dict[str, list[list[str]]]] = {
    "tabs": {"vaccines": [], "prescriptions": [], "dental records": [], "physicals": []}
}
PORTAL = {"inbox": [{"id": "p-1", "from": "Clinic", "subject": "Hello", "body": "x"}], "sent": []}
GMAIL = {"id": "g-1", "date": "2026-12-10", "from": "eob@insurer.example.com", "subject": "EOB", "body": "x"}
DIRECTORY = {"provider": "Bright Smile Dental", "network": "in_network"}
RX_STATUS = {
    "pharmacy": "Walgreens #10001",
    "prescriptions": [{"rx": "RX-1", "drug": "Examplol", "status": "ready", "date": DAY}],
}
REFILL = {
    "rx": "RX-1",
    "drug": "Examplol",
    "prescriber": "Example Primary Care",
    "portal": "tebra",
    "pharmacy": "Walgreens #10001",
    "last_fill": "2026-11-01",
    "days_supply": 30,
}
SITE = {"provider": "Bright Smile Dental", "url": "https://bright.example.com", "services": ["cleaning"]}


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def make_home(tmp_path: Path) -> Path:
    home = build_home(tmp_path / "home")
    (home / "cadences.jsonl").write_text(
        json.dumps({"service": "physical", "interval_months": 12, "last_done": "2026-01-05"}) + "\n"
    )
    (home / "plan.json").write_text(json.dumps({"directory_url": directory_url(tmp_path)}))
    return home


def directory_url(tmp_path: Path) -> str:
    page = tmp_path / "directory.json"
    page.write_text(json.dumps([DIRECTORY]))
    return page.as_uri()


def stub_bin(home: Path) -> Path:
    stubs = home.parent / "stub-bin"
    stubs.mkdir(exist_ok=True)
    gcloud = stubs / "gcloud"
    gcloud.write_text("#!/bin/sh\nexit 1\n")
    gcloud.chmod(0o755)
    return stubs


def make_fixtures(tmp_path: Path) -> Path:
    fixtures = tmp_path / "fixtures"
    (fixtures / "portals").mkdir(parents=True)
    (fixtures / "calendar.json").write_text(json.dumps(CALENDAR))
    (fixtures / "sheet.json").write_text(json.dumps(SHEET))
    for name in ("tebra", "athenahealth"):
        (fixtures / "portals" / f"{name}.json").write_text(json.dumps(PORTAL))
    (fixtures / "gmail.jsonl").write_text(json.dumps(GMAIL) + "\n")
    (fixtures / "directory.jsonl").write_text(
        json.dumps({"directory_url": directory_url(tmp_path), **DIRECTORY}) + "\n"
    )
    (fixtures / "sites.jsonl").write_text(json.dumps(SITE) + "\n")
    (fixtures / "drive.json").write_text(json.dumps({"files": []}))
    (fixtures / "rx").mkdir()
    (fixtures / "rx" / "status.json").write_text(json.dumps(RX_STATUS))
    (fixtures / "rx" / "refills.jsonl").write_text(json.dumps(REFILL) + "\n")
    return fixtures


def live_check(home: Path, cwd: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "MEDBOT_HOME": str(home),
        "MEDBOT_READ_ONLY": "0",
        "PYTHONPATH": str(ROOT / "src" / "python"),
        "PATH": os.pathsep.join([str(stub_bin(home)), os.environ.get("PATH", "")]),
    }
    return run_medbot(["live-check", "--today", DAY, *extra], env=env, cwd=cwd)


def results(home: Path) -> tuple[list[dict[str, object]], dict[str, object]]:
    rows = [json.loads(line) for line in (home / "runs" / "live" / DAY / "results.jsonl").read_text().splitlines()]
    return rows[:-1], rows[-1]


def by_fr(rows: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    return {str(row["fr"]): row for row in rows}


def test_fr22_one_command_runs_every_read_step_with_read_only_forced(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    done = live_check(home, tmp_path, "--fixtures", str(make_fixtures(tmp_path)))
    rows, _ = results(home)
    assert sorted(by_fr(rows)) == sorted(live.REGISTRY)
    assert set(by_fr(rows)) >= READ_SOURCES
    assert {row["result"] for row in rows} == {"fixture_pass"}, rows
    assert json.loads(done.stdout.strip().splitlines()[-1])["read_only"] is True


def test_fr22_output_goes_only_under_runs_live_date_ending_in_one_summary(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    before = snapshot(home)
    live_check(home, cwd)
    after = snapshot(home)
    changed = {path for path in after if before.get(path) != after[path]} | (set(before) - set(after))
    assert changed and all(path.startswith(f"runs/live/{DAY}/") for path in changed), changed
    assert not list(cwd.iterdir())
    rows, summary = results(home)
    assert summary["summary"] is True and summary["features"] == len(rows)
    assert all(row["result"] in {"pass", "fail"} for row in rows)
    assert all(row["failed"] for row in rows if row["result"] == "fail")


def test_fr22_a_write_during_the_check_is_refused_and_fails_that_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    target = home / "ledger.jsonl"

    def writes(context: live.Context) -> None:
        del context
        effects.append_jsonl(target, [{"row": 1}])

    monkeypatch.setenv("MEDBOT_HOME", str(home))
    monkeypatch.setenv("MEDBOT_READ_ONLY", "0")
    monkeypatch.setattr(readonly, "PLANNED", [])
    monkeypatch.setitem(live.REGISTRY, "FR-999", live.Entry("FR-999", "writes the ledger", writes))
    CliRunner().invoke(app, ["live-check", "--today", DAY, "--fixtures", str(make_fixtures(tmp_path))])
    rows, _ = results(home)
    row = by_fr(rows)["FR-999"]
    assert not target.exists()
    assert row["result"] == "fail" and "append" in str(row["failed"]) and str(target) in str(row["failed"])
    assert {r["result"] for fr, r in by_fr(rows).items() if fr != "FR-999"} == {"fixture_pass"}


def test_fr22_a_missing_login_fails_only_that_feature_with_needs_david(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "plan.json").unlink()
    live_check(home, tmp_path)
    rows = by_fr(results(home)[0])
    assert sorted(rows) == sorted(live.REGISTRY)
    assert rows["FR-9"]["result"] == "fail" and "NEEDS DAVID: Gmail login" in str(rows["FR-9"]["needs_david"])
    assert rows["FR-11"]["result"] == "fail" and "NEEDS DAVID: Google login" in str(rows["FR-11"]["needs_david"])
    assert rows["FR-14"]["result"] == "fail" and "NEEDS DAVID: tebra login" in str(rows["FR-14"]["needs_david"])
    assert rows["FR-1"]["result"] == "pass" and rows["FR-16"]["result"] == "pass"


def test_fr22_a_fixture_run_says_so_never_passes_and_leaves_product_md_alone(tmp_path: Path) -> None:
    product = hashlib.sha256((ROOT / "PRODUCT.md").read_bytes()).hexdigest()
    home = make_home(tmp_path)
    live_check(home, tmp_path, "--fixtures", str(make_fixtures(tmp_path)))
    live_check(home, tmp_path)
    rows, summary = results(home)
    assert hashlib.sha256((ROOT / "PRODUCT.md").read_bytes()).hexdigest() == product
    assert summary["sources"] == "live"
    home_two = make_home(tmp_path / "two")
    live_check(home_two, tmp_path, "--fixtures", str(make_fixtures(tmp_path / "two")))
    rows, summary = results(home_two)
    assert summary["sources"] == "fixtures" and {row["sources"] for row in rows} == {"fixtures"}
    assert "pass" not in {row["result"] for row in rows}


def test_fr22_the_nightly_run_is_a_command_of_the_root_app_with_no_schedule_in_the_repo() -> None:
    import tomllib

    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert list(scripts) == ["medbot"]
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert not [name for name in tracked.splitlines() if name.endswith(".plist") or "crontab" in name]
    assert "live-check" in CliRunner().invoke(app, ["--help"]).stdout


def test_fr22_a_home_without_a_profile_still_reports_every_feature(tmp_path: Path) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    live_check(home, tmp_path)
    rows = by_fr(results(home)[0])
    assert sorted(rows) == sorted(live.REGISTRY)
    assert rows["FR-21"]["result"] == "fail" and "profile.toml" in str(rows["FR-21"]["failed"])
    for fr in ("FR-1", "FR-3", "FR-6", "FR-15", "FR-21"):
        assert "NEEDS DAVID" in str(rows[fr].get("needs_david")) and "profile.toml" in str(rows[fr]["failed"]), rows[fr]


def test_fr22_an_empty_home_never_passes_approval_metric_or_ledger(tmp_path: Path) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    live_check(home, tmp_path)
    rows = by_fr(results(home)[0])
    for fr in ("FR-5", "FR-7", "FR-8"):
        assert rows[fr]["result"] == "fail", rows[fr]
        assert "NEEDS DAVID" in str(rows[fr].get("needs_david")) and "profile.toml" in str(rows[fr]["failed"]), rows[fr]


def test_fr22_a_profile_without_its_fsa_section_names_it_with_needs_david(tmp_path: Path) -> None:
    home = tmp_path / "auth-only-home"
    home.mkdir()
    (home / "profile.toml").write_text('[google]\nauth = "gcloud"\n')
    live_check(home, tmp_path)
    rows = by_fr(results(home)[0])
    for fr in ("FR-1", "FR-5", "FR-21"):
        assert rows[fr]["result"] == "fail", rows[fr]
        assert "NEEDS DAVID" in str(rows[fr].get("needs_david")) and "[fsa]" in str(rows[fr]["failed"]), rows[fr]


def test_fr22_a_missing_stand_in_fails_its_feature_and_names_the_file(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    fixtures = make_fixtures(tmp_path)
    (fixtures / "gmail.jsonl").unlink()
    (fixtures / "directory.jsonl").unlink()
    live_check(home, tmp_path, "--fixtures", str(fixtures))
    rows = by_fr(results(home)[0])
    assert rows["FR-9"]["result"] == "fail" and "gmail.jsonl" in str(rows["FR-9"]["failed"])
    assert rows["FR-15"]["result"] == "fail" and "directory.jsonl" in str(rows["FR-15"]["failed"])
    assert rows["FR-16"]["result"] == "fixture_pass"


def test_fr22_a_missing_mailbox_fails_the_features_that_read_mail(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "mail" / "messages.jsonl").unlink()
    live_check(home, tmp_path)
    rows = by_fr(results(home)[0])
    for fr in ("FR-2", "FR-6", "FR-16"):
        assert rows[fr]["result"] == "fail" and "NEEDS DAVID: mailbox" in str(rows[fr]["needs_david"]), rows[fr]
    assert rows["FR-1"]["result"] == "pass"


def test_fr22_a_bad_date_is_a_one_line_error_and_writes_nothing(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    before = snapshot(home)
    env = {**os.environ, "MEDBOT_HOME": str(home), "PYTHONPATH": str(ROOT / "src" / "python")}
    for bad in ("2026-13-45", "tomorrow", "../../escape"):
        done = run_medbot(["live-check", "--today", bad], env=env, cwd=tmp_path)
        assert done.returncode == 1 and done.stderr.startswith("medbot: ") and "Traceback" not in done.stderr, bad
    assert snapshot(home) == before
