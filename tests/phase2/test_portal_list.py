import json
from pathlib import Path

import pytest
from medbot.cli import app
from medbot.home import MedbotError
from typer.testing import CliRunner

RUNNER = CliRunner()
PLANNED = "athenahealth"
FSA = '[fsa]\nplan_year_start = "2026-01-01"\nplan_year_end = "2026-12-31"\n'


def profile(home: Path, portals: dict[str, str]) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    blocks = "".join(
        f'\n[[provider]]\nname = "{name}"\ncategory = "medical"\nportal = "{portal}"\n'
        for name, portal in portals.items()
    )
    (home / "profile.toml").write_text(FSA + blocks, encoding="utf-8")
    return {"MEDBOT_HOME": str(home)}


def listed(env: dict[str, str]) -> list[dict[str, object]]:
    result = RUNNER.invoke(app, ["portal", "list"], env=env)
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]


def states(rows: list[dict[str, object]]) -> dict[str, object]:
    return {str(row["portal"]): row["state"] for row in rows}


def test_fr29_portal_list_has_tebra_as_the_only_active_portal(tmp_path: Path) -> None:
    found = states(listed({"MEDBOT_HOME": str(tmp_path / "no-home")}))
    assert {name for name, state in found.items() if state == "active"} == {"tebra"}
    assert PLANNED in found
    assert set(found.values()) == {"active", "planned"}


@pytest.mark.parametrize("portal", ["examplechart", "sample-health-portal", "Patient Hub Test"])
def test_fr29_a_profile_portal_not_on_the_list_is_reported_as_added_planned(tmp_path: Path, portal: str) -> None:
    rows = listed(profile(tmp_path, {"Example Clinic": portal, "Other Clinic": "tebra"}))
    added = [row for row in rows if row.get("added")]
    assert [(row["portal"], row["state"]) for row in added] == [(portal, "planned")]


@pytest.mark.parametrize("portal", ["examplechart", "sample-health-portal"])
def test_fr29_an_added_portal_stays_on_the_list_once(tmp_path: Path, portal: str) -> None:
    env = profile(tmp_path, {"Example Clinic": portal, "Second Clinic": portal})
    listed(env)
    again = listed(env)
    assert [row["state"] for row in again if row["portal"] == portal] == ["planned"]
    assert not [row for row in again if row.get("added")]


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def portal_args(command: str, portal: str, root: Path) -> list[str]:
    recorded = ["--recorded", str(root / "recorded.json")]
    if command == "sync":
        return ["portal", "sync", portal, *recorded, "--store", str(root / "store.jsonl"), "--trace", str(root / "t")]
    if command == "sent":
        return ["portal", "sent", portal, *recorded]
    draft = {"id": "d1", "kind": "refill", "portal": portal, "provider": "P", "service": "s", "at": "a", "text": "t"}
    (root / "outbox.jsonl").write_text(json.dumps(draft) + "\n", encoding="utf-8")
    return ["portal", "approve", "d1", "--outbox", str(root / "outbox.jsonl"), *recorded, "--trace", str(root / "t")]


@pytest.mark.parametrize("command", ["sync", "sent", "approve"])
@pytest.mark.parametrize("portal", [PLANNED, "examplechart"])
def test_fr29_a_portal_command_against_a_planned_portal_stops_and_changes_nothing(
    tmp_path: Path, command: str, portal: str
) -> None:
    env = profile(tmp_path / "home", {"Example Clinic": "examplechart"})
    listed(env)
    work = tmp_path / "work"
    work.mkdir()
    inbox = [{"id": "m1", "from": "P", "subject": "s", "body": "b"}]
    (work / "recorded.json").write_text(json.dumps({"portal": portal, "inbox": inbox, "sent": []}), encoding="utf-8")
    args = portal_args(command, portal, work)
    before = snapshot(tmp_path)
    result = RUNNER.invoke(app, args, env=env)
    assert result.exit_code == 1
    assert not [line for line in result.stdout.splitlines() if line.startswith("{")]
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("portal", ["Tebra", "TEBRA", "AthenaHealth"])
def test_fr29_portal_names_match_regardless_of_case(tmp_path: Path, portal: str) -> None:
    rows = listed(profile(tmp_path, {"Example Clinic": portal}))
    assert not [row for row in rows if row.get("added")]


@pytest.mark.parametrize("broken", ["profile.toml", "portals.toml"])
def test_fr29_a_corrupt_profile_or_portal_list_stops(tmp_path: Path, broken: str) -> None:
    env = profile(tmp_path, {"Example Clinic": "tebra"})
    (tmp_path / broken).write_text("[[portal]\nname = ", encoding="utf-8")
    result = RUNNER.invoke(app, ["portal", "list"], env=env)
    assert isinstance(result.exception, MedbotError)
