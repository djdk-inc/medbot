import json
import subprocess
import sys
from pathlib import Path

import pytest

DIRECTORY = "https://directory.example-health.test/ppo"


def write(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    write(
        tmp_path / "sites.jsonl",
        [
            {"provider": "Bright", "url": "https://b.test/s", "services": ["dental cleaning"]},
            {"provider": "Harbor", "url": "https://h.test/s", "services": ["braces"]},
            {
                "provider": "Lake",
                "url": "https://l.test/s",
                "services": ["dental cleaning"],
                "claims_in_network": ["X"],
            },
        ],
    )
    write(
        tmp_path / "directory.jsonl",
        [
            {"directory_url": DIRECTORY, "provider": "Bright", "network": "in_network"},
            {"directory_url": DIRECTORY, "provider": "Harbor", "network": "out_of_network"},
            {"directory_url": "https://other.test/x", "provider": "Lake", "network": "in_network"},
        ],
    )
    (tmp_path / "plan.json").write_text(json.dumps({"directory_url": DIRECTORY}), encoding="utf-8")
    return tmp_path


def run(sources: Path, provider: str) -> dict[str, str]:
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "medbot",
            "provider-check",
            "--provider",
            provider,
            "--service",
            "dental cleaning",
            "--plan",
            str(sources / "plan.json"),
            "--sources",
            str(sources),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout)


@pytest.mark.parametrize(
    ("provider", "offers", "network"),
    [
        ("Bright", "offers", "in_network"),
        ("Harbor", "does_not_offer", "out_of_network"),
        ("Lake", "offers", "unknown"),
        ("Nobody", "unknown", "unknown"),
    ],
)
def test_provider_check(sources: Path, provider: str, offers: str, network: str) -> None:
    out = run(sources, provider)
    assert (out["offers"], out["network"]) == (offers, network)
    assert out["network_source"] == DIRECTORY
    assert out["offers_source"]


def test_key_order(sources: Path) -> None:
    assert list(run(sources, "Bright")) == ["offers", "offers_source", "network", "network_source"]


def test_fr15_an_html_directory_page_is_unknown_not_a_crash(tmp_path: Path) -> None:
    page = tmp_path / "directory.html"
    page.write_text("<html><body>Find a doctor: Bright Smile Dental</body></html>", encoding="utf-8")
    site = tmp_path / "site.html"
    site.write_text("<html><body>We offer dental cleaning.</body></html>", encoding="utf-8")
    (tmp_path / "plan.json").write_text(json.dumps({"directory_url": page.as_uri()}), encoding="utf-8")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "medbot",
            "provider-check",
            "--provider",
            "Bright Smile Dental",
            "--service",
            "dental cleaning",
            "--plan",
            str(tmp_path / "plan.json"),
            "--site-url",
            site.as_uri(),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "offers": "offers",
        "offers_source": site.as_uri(),
        "network": "unknown",
        "network_source": page.as_uri(),
    }
