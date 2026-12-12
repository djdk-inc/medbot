from pathlib import Path

import pytest
from medbot.home import Home, MedbotError, access_token, google_auth


def home_with(tmp_path: Path, profile: str) -> Home:
    (tmp_path / "profile.toml").write_text(profile)
    return Home(tmp_path)


@pytest.mark.parametrize(
    ("profile", "expected"),
    [("", "token_file"), ('[google]\nauth = "gcloud"\n', "gcloud"), ('[google]\nauth = "token_file"\n', "token_file")],
)
def test_google_auth_comes_from_the_profile(tmp_path: Path, profile: str, expected: str) -> None:
    assert google_auth(home_with(tmp_path, profile)) == expected


def test_a_token_file_wins_over_gcloud(tmp_path: Path) -> None:
    home = home_with(tmp_path, '[google]\nauth = "gcloud"\n')
    home.google_token.parent.mkdir(parents=True)
    home.google_token.write_text("synthetic-token\n")
    assert access_token(home, home.google_token, "Google") == "synthetic-token"


def test_no_token_file_and_no_gcloud_opt_in_needs_david(tmp_path: Path) -> None:
    home = home_with(tmp_path, "")
    with pytest.raises(MedbotError, match=r"NEEDS DAVID: Google login: .*auth = \"gcloud\""):
        access_token(home, home.google_token, "Google")
