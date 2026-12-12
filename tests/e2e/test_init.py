from pathlib import Path

from tests.support.medhome import ROOT, TODAY, last_json, medbot, ok


def test_init_builds_an_empty_data_home_that_runs_and_holds_no_secret(tmp_path: Path) -> None:
    home = tmp_path / "DATA" / "medbot"
    created = last_json(home, "init")
    assert created["home"] == str(home)
    example = (ROOT / "docs" / "profile.example.toml").read_text(encoding="utf-8")
    assert (home / "profile.toml").read_text(encoding="utf-8") == example
    assert all((home / name).is_dir() for name in ("charges", "mail", "secrets"))
    assert list((home / "secrets").iterdir()) == []
    assert last_json(home, "run", "--today", TODAY)["open_items"] == 0
    sync = medbot(home, "gmail-sync")
    assert sync.returncode != 0
    assert "NEEDS DAVID: Gmail login" in sync.stderr


def test_init_never_overwrites_an_existing_profile(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ok(home, "init")
    (home / "profile.toml").write_text("edited", encoding="utf-8")
    again = medbot(home, "init")
    assert again.returncode != 0
    assert "already has a profile.toml" in again.stderr
    assert (home / "profile.toml").read_text(encoding="utf-8") == "edited"
