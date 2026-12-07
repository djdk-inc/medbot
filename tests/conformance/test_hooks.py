import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
HOOKS = ROOT / "scripts" / "hooks"


def hook(name: str, event: Mapping[str, object], cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HOOKS / name)],
        input=json.dumps(event),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def denied(command: str) -> bool:
    result = hook("guard.py", {"tool_name": "Bash", "tool_input": {"command": command}})
    assert result.returncode == 0, result.stderr
    return '"deny"' in result.stdout


def test_guard_denies_bypassing_the_gate() -> None:
    assert denied("git commit --no-verify -m x")
    assert denied("git commit -nm x")
    assert denied("git push --no-verify origin work/x")
    assert denied("git push --force origin main")
    assert denied("git push origin main")
    assert denied("git push origin HEAD:main")
    assert denied("git config core.hooksPath /dev/null")
    assert denied("git -c core.hookspath=/dev/null push origin work/x")
    assert denied("LEFTHOOK=0 git commit -m x")
    assert denied("git push --force origin work/x")
    assert denied("git push --force-with-lease origin work/x")
    assert denied("git push -f origin work/x")
    assert denied("git push origin +work/x")
    assert denied("gh repo delete djdk-inc/x --yes")


def test_guard_allows_ordinary_work() -> None:
    assert not denied("git status")
    assert not denied("git commit -m 'note the main idea'")
    assert not denied("git push -u origin work/main-menu")
    assert not denied("uv run python scripts/land.py")
    assert not denied("land work/a work/b")
    assert not denied("git push -u origin HEAD")


def init_repo(path: Path, branch: str) -> None:
    for args in (["init", "-q", "-b", branch], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=path, check=True)


def test_guard_denies_edits_on_main_and_to_frozen_checkers(tmp_path: Path) -> None:
    on_main = tmp_path / "on-main"
    on_main.mkdir()
    init_repo(on_main, "main")
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(on_main / "a.py")}}
    assert '"deny"' in hook("guard.py", edit).stdout
    on_work = tmp_path / "on-work"
    on_work.mkdir()
    init_repo(on_work, "work/x")
    edit = {"tool_name": "Write", "tool_input": {"file_path": str(on_work / "new" / "b.py")}}
    assert '"deny"' not in hook("guard.py", edit).stdout
    goal = tmp_path / "goal"
    goal.mkdir()
    (goal / "check.py").write_text("")
    (goal / "check.py.sha256").write_text("x  check.py\n")
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(goal / "check.py")}}
    assert "frozen" in hook("guard.py", edit).stdout


def test_stop_gate_lets_a_clean_tree_stop(tmp_path: Path) -> None:
    init_repo(tmp_path, "work/x")
    result = hook("stop_gate.py", {"stop_hook_active": False, "cwd": str(tmp_path)}, cwd=tmp_path)
    assert result.returncode == 0
    assert '"block"' not in result.stdout


def test_stop_gate_blocks_on_a_tampered_goal(tmp_path: Path) -> None:
    init_repo(tmp_path, "work/x")
    goal = tmp_path / "goal-dir"
    goal.mkdir()
    (goal / "check.py").write_text("print('ok')\n")
    (goal / "check.py.sha256").write_text("0" * 64 + "  check.py\n")
    (tmp_path / ".git" / "info" / "exclude").write_text("goal-dir/\nwork/\n")
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "goal").write_text(str(goal))
    result = hook("stop_gate.py", {"stop_hook_active": False, "cwd": str(tmp_path)}, cwd=tmp_path)
    assert '"block"' in result.stdout
    assert "sha256" in result.stdout


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def test_tests_ignore_the_git_environment_of_the_hook_running_them(tmp_path: Path) -> None:
    pushed = tmp_path / "pushed"
    pushed.mkdir()
    init_repo(pushed, "trunk")
    linked = tmp_path / "linked"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "work/pushed", str(linked)], cwd=pushed, check=True)
    head = git_out(linked, "rev-parse", "HEAD")
    hook_env = {
        **os.environ,
        "GIT_DIR": git_out(linked, "rev-parse", "--absolute-git-dir"),
        "GIT_WORK_TREE": str(linked),
        "GIT_INDEX_FILE": git_out(linked, "rev-parse", "--path-format=absolute", "--git-path", "index"),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"{Path(__file__).relative_to(ROOT)}::test_stop_gate_lets_a_clean_tree_stop",
            f"{Path(__file__).relative_to(ROOT)}::test_stop_gate_blocks_on_a_tampered_goal",
        ],
        cwd=ROOT,
        env=hook_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-2000:]
    assert git_out(linked, "rev-parse", "HEAD") == head
    assert git_out(pushed, "config", "--bool", "core.bare") == "false"


def test_after_edit_reports_a_comment(tmp_path: Path) -> None:
    target = ROOT / "work" / "after-edit-probe.py"
    target.parent.mkdir(exist_ok=True)
    target.write_text("# a comment\nVALUE = 1\n")
    try:
        result = hook("after_edit.py", {"tool_name": "Write", "tool_input": {"file_path": str(target)}})
    finally:
        target.unlink()
    assert '"block"' in result.stdout
    assert "no-comments" in result.stdout
