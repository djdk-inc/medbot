import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
CANARIES = {
    "no-comments": "# a comment\nVALUE = 1\n",
    "no-debug-print": "VALUE = 1\nprint(VALUE)\n",
}


def scan(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / ".venv" / "bin" / "ast-grep"), "scan", "--config", str(ROOT / "sgconfig.yml"), str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_every_rule_has_a_canary() -> None:
    rules = sorted(path.stem for path in (ROOT / "rules").glob("*.yml"))
    assert rules == sorted(CANARIES), f"rules without a canary, or canaries without a rule: {rules}"


def test_every_rule_rejects_its_canary(tmp_path: Path) -> None:
    for rule, source in CANARIES.items():
        canary = tmp_path / f"{rule.replace('-', '_')}.py"
        canary.write_text(source)
        result = scan(canary)
        assert result.returncode != 0, f"{rule} let its canary through"
        assert rule in result.stdout + result.stderr


def test_a_marked_exception_passes(tmp_path: Path) -> None:
    canary = tmp_path / "marked.py"
    canary.write_text("VALUE = 1  # exception: mirrors the wire format\n")
    assert scan(canary).returncode == 0
