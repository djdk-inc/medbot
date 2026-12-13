import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
CASES = ROOT / "tests" / "fixtures" / "directory"
ROWS: list[dict[str, str]] = json.loads((CASES / "cases.json").read_text(encoding="utf-8"))
SHIPPED = tomllib.loads((ROOT / "config" / "directories.toml").read_text(encoding="utf-8"))
BASES = {row["insurer"]: row["fhir_base"] for row in SHIPPED["directory"]}


def provider_check(case: Path, provider: str) -> dict[str, str]:
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "medbot",
            "provider-check",
            "--provider",
            provider,
            "--service",
            "dermatology",
            "--plan",
            str(case / "plan.json"),
            "--sources",
            str(case),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout)


def directory_of(case: Path) -> str:
    plan = json.loads((case / "plan.json").read_text(encoding="utf-8"))
    return str(plan["directory_url"]) if "directory_url" in plan else BASES[plan["insurer"]] + "/PractitionerRole"


@pytest.mark.parametrize("row", ROWS, ids=[row["case"] for row in ROWS])
def test_fr15_network_status_read_from_a_recorded_directory(row: dict[str, str]) -> None:
    case = CASES / row["case"]
    out = provider_check(case, row["provider"])
    if row["expected"] == "failed":
        assert out["result"] == "Failed", row["provenance"]
        return
    assert list(out) in (
        ["offers", "offers_source", "network", "network_source"],
        ["offers", "skipped", "offers_source", "network", "network_source"],
    )
    assert out["network"] == row["expected"], row["provenance"]
    assert out["network_source"] == directory_of(case)


def test_fr15_the_eval_covers_every_status_and_both_page_kinds() -> None:
    assert {row["expected"] for row in ROWS} == {"in_network", "out_of_network", "unknown", "failed"}
    assert any(row["case"].startswith("html-") for row in ROWS)
    assert sum(row["provenance"].startswith("recorded") for row in ROWS) >= 2
