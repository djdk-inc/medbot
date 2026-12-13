import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from scripts.gate import SETUP, full_plan

ROOT = Path(__file__).resolve().parent.parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))


def triggers(workflow: Path) -> set[str]:
    text = workflow.read_text(encoding="utf-8")
    block = re.search(r"^(?:on|\"on\"|'on'):[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", text, flags=re.MULTILINE)
    assert block is not None, f"{workflow.name}: `on:` must be a block of triggers"
    return set(re.findall(r"^  ([A-Za-z_]+):", block.group(1), flags=re.MULTILINE))


def test_every_workflow_runs_only_by_hand() -> None:
    assert WORKFLOWS, "no workflow files to check"
    assert {workflow.name: triggers(workflow) for workflow in WORKFLOWS} == {
        workflow.name: {"workflow_dispatch"} for workflow in WORKFLOWS
    }


def pre_push_jobs() -> list[dict[str, object]]:
    data = tomllib.loads((ROOT / "lefthook.toml").read_text(encoding="utf-8"))
    return list(data["pre-push"]["jobs"])


def test_the_pre_push_hook_is_the_gate() -> None:
    gate = next(job for job in pre_push_jobs() if str(job["run"]).endswith("scripts/pre-push"))
    assert gate["use_stdin"] is True
    assert str(gate["run"]).startswith("unset $(git rev-parse --local-env-vars);")
    assert "scripts/gate.py --pre-push" in (ROOT / "scripts" / "gate").read_text(encoding="utf-8")


def wrapper_repo(tmp_path: Path, gate_exit: int) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "pre-push", repo / "scripts" / "pre-push")
    (repo / "scripts" / "gate").write_text(f"#!/bin/sh\ncat >/dev/null\nexit {gate_exit}\n", encoding="utf-8")
    (repo / "scripts" / "gate").chmod(0o755)
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout
    return repo, head.strip()


def push(repo: Path, stdin: str) -> int:
    return subprocess.run(["bash", "scripts/pre-push"], cwd=repo, input=stdin, text=True, check=False).returncode


def test_a_green_push_of_a_clean_head_writes_the_land_gate_record(tmp_path: Path) -> None:
    repo, head = wrapper_repo(tmp_path, 0)
    assert push(repo, f"refs/heads/x {head} refs/heads/x {'0' * 40}\n") == 0
    assert (repo / ".git" / "land" / "gate" / head).is_file()


def test_a_red_push_fails_and_writes_no_record(tmp_path: Path) -> None:
    repo, head = wrapper_repo(tmp_path, 1)
    assert push(repo, f"refs/heads/x {head} refs/heads/x {'0' * 40}\n") == 1
    assert not (repo / ".git" / "land" / "gate").exists()


def test_a_push_of_only_deletes_or_tags_is_not_gated(tmp_path: Path) -> None:
    repo, head = wrapper_repo(tmp_path, 1)
    stdin = f"(delete) {'0' * 40} refs/heads/x {head}\nrefs/tags/v1 {head} refs/tags/v1 {'0' * 40}\n"
    assert push(repo, stdin) == 0


def test_the_full_gate_runs_every_check_the_workflows_list() -> None:
    commands = " ".join(" ".join(step.cmd) for step in (*SETUP, *full_plan(()).steps))
    workflow_tools = {
        "sync --locked",
        "scripts/setup.py",
        "lock --check",
        "mirror check",
        "gitleaks",
        "semgrep",
        "scripts/audit.py",
        "zizmor",
    }
    workflow_tools |= {"ruff check", "ruff format --check", "pyright", "pytest", "evals/run.py"}
    assert {tool for tool in workflow_tools if tool not in commands} == set()
