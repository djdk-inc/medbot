import json
import subprocess
import sys
from pathlib import Path

import pytest

CASES = Path(__file__).parents[1] / "fixtures" / "directory"
ROWS: list[dict[str, str]] = json.loads((CASES / "cases.json").read_text(encoding="utf-8"))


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


@pytest.mark.parametrize("row", ROWS, ids=[row["case"] for row in ROWS])
def test_fr15_network_status_read_from_a_recorded_directory(row: dict[str, str]) -> None:
    case = CASES / row["case"]
    out = provider_check(case, row["provider"])
    assert out["network"] == row["expected"], row["provenance"]
    assert out["network_source"].startswith("https://")


def test_fr15_the_eval_covers_every_status_and_both_page_kinds() -> None:
    assert {row["expected"] for row in ROWS} == {"in_network", "out_of_network", "unknown"}
    assert any(row["case"].startswith("html-") for row in ROWS)
    assert sum(row["provenance"].startswith("recorded") for row in ROWS) >= 2
