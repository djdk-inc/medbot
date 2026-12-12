import subprocess
from pathlib import Path

import pytest
from medbot.cleanse import scan_repo, scan_text

ROOT = Path(__file__).resolve().parent.parent.parent


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_fr10_e5_1_this_repo_holds_no_personal_item_in_tree_or_history() -> None:
    found = scan_repo(ROOT, extra=[])
    assert found == [], found


def test_fr10_e5_1_a_planted_identifier_in_history_is_named_and_a_clean_repo_passes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "notes.txt").write_text("nothing personal here\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "clean")
    assert scan_repo(repo, extra=["Jordan Realname"]) == []
    (repo / "notes.txt").write_text("member 123-45-6789 Jordan Realname\n", encoding="utf-8")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "leak")
    (repo / "notes.txt").write_text("nothing personal here\n", encoding="utf-8")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "remove from tree")
    found = scan_repo(repo, extra=["Jordan Realname"])
    kinds = {item.kind for item in found}
    assert {"ssn", "profile"} <= kinds
    assert all(item.where.startswith("history") for item in found)


GIT_INDEX_LINES = ["index 320c638..9665241 100644", "index 0000000..4111111 100644", "index 4111111..1111111"]


def test_fr10_git_diff_index_lines_in_history_are_not_card_numbers(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "notes.txt").write_text("nothing personal here\n", encoding="utf-8")
    git(repo, "add", "-A")
    message = "clean\n\n" + "\n".join(GIT_INDEX_LINES)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message)
    assert scan_repo(repo, extra=[]) == []


def test_fr10_text_scan_flags_card_numbers_and_personal_email_but_not_synthetic_ones() -> None:
    assert {item.kind for item in scan_text("card 4111 1111 1111 1111", "x", [])} == {"card"}
    assert {item.kind for item in scan_text("mail me at someone@gmail.com", "x", [])} == {"email"}
    assert scan_text("eob@insurer.example.com 4242 order 1234567890", "x", []) == []


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("donotreply@rxorder.walgreens.com", False),
        ("no-reply_at_kareo_com_ab12cd34_x9yz@icloud.com", False),
        ("no-reply_at_kareo_com_qq11ww22ee33_rr44tt55@icloud.com", True),
        ("someone@walgreens.com", True),
    ],
)
def test_fr10_system_senders_and_the_synthetic_relay_pass_but_real_relays_do_not(text: str, flagged: bool) -> None:
    assert bool(scan_text(text, "x", [])) is flagged
