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


def site_check(tmp_path: Path, name: str, page_text: str) -> tuple[int, dict[str, str], str]:
    directory = tmp_path / "directory.json"
    directory.write_text(json.dumps([{"provider": "Bright Smile Dental", "network": "in_network"}]), encoding="utf-8")
    (tmp_path / "plan.json").write_text(json.dumps({"directory_url": directory.as_uri()}), encoding="utf-8")
    site = tmp_path / f"{name}.html"
    site.write_text(f"<html><body>{page_text}</body></html>", encoding="utf-8")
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
    out: dict[str, str] = json.loads(done.stdout.splitlines()[-1]) if done.stdout.strip() else {}
    return done.returncode, out, site.as_uri()


UNCLEAR_PAGES = {
    "hedged": "Call us to ask whether dental cleaning is available at your visit.",
    "maybe": "Dental cleaning may be offered at some of our locations.",
    "question": "Do we do dental cleaning? Contact the front desk.",
    "silent": "Welcome to Bright Smile Dental. Parking is free and we are open on Saturdays.",
    "soon": "Dental cleaning is coming soon.",
    "ask us whether": "Ask us whether we do dental cleaning.",
    "could": "Dental cleaning could be available.",
    "considering": "We are considering adding dental cleaning.",
    "planned": "Dental cleaning is planned.",
    "inquire": "Inquire about dental cleaning.",
    "title only": "</body><head><title>Dental cleaning</title></head><body>Welcome.",
}


def test_fr30_a_page_that_is_unclear_about_the_service_is_skipped_with_its_source(tmp_path: Path) -> None:
    for name, text in UNCLEAR_PAGES.items():
        code, out, url = site_check(tmp_path, name.replace(" ", "-"), text)
        assert code == 0, name
        assert (out.get("offers"), out.get("skipped"), out.get("offers_source")) == ("skipped", "unclear", url), name
        assert out.get("network") == "in_network", name


CLEAR_PAGES = {
    "we offer": ("We offer dental cleaning, fillings and x-rays.", "offers"),
    "service list": ("Our services: dental cleaning, whitening, fillings.", "offers"),
    "negated": ("We do not offer dental cleaning; we are an orthodontics practice.", "does_not_offer"),
    "no longer": ("We no longer offer dental cleaning.", "does_not_offer"),
    "list without it": ("Our services: braces, retainers, aligners.", "does_not_offer"),
    "isnt available": ("Dental cleaning isn't available.", "does_not_offer"),
    "unavailable": ("Dental cleaning is unavailable.", "does_not_offer"),
    "discontinued": ("Dental cleaning has been discontinued.", "does_not_offer"),
    "cant provide": ("We can't provide dental cleaning.", "does_not_offer"),
    "never": ("We never offer dental cleaning.", "does_not_offer"),
    "no service": ("No dental cleaning.", "does_not_offer"),
    "script only": ('<script>var s = "dental cleaning";</script><p>Services: crowns</p>', "does_not_offer"),
    "nbsp": ("We offer dental&nbsp;cleaning.", "offers"),
    "curly cant": ("We can\u2019t provide dental cleaning.", "does_not_offer"),
    "curly dont": ("We don\u2019t offer dental cleaning.", "does_not_offer"),
    "hedge inside a name": ("Get dental cleaning at Mayfield with Dr Couldridge.", "offers"),
}


def test_fr30_pages_that_clearly_say_yes_or_no_keep_todays_answers(tmp_path: Path) -> None:
    for name, (text, offers) in CLEAR_PAGES.items():
        code, out, url = site_check(tmp_path, name.replace(" ", "-"), text)
        assert code == 0, name
        assert out == {
            "offers": offers,
            "offers_source": url,
            "network": "in_network",
            "network_source": (tmp_path / "directory.json").as_uri(),
        }, name
