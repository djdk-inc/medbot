import os
import re
import subprocess
import sys
import time
import tomllib
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "work" / "gate"
DOCS = re.compile(r"(\.md$|^LICENSE$|^docs/)")
TEST_FILE = re.compile(r"^tests/(?!conformance/|support/)(.+/)?test_[^/]+\.py$")
EVALS = re.compile(r"^evals/")
BUDGET = re.compile(r"perf|budget")
NULL_SHA = re.compile(r"^0+$")
UV = ("uv", "run", "--frozen")
PYTEST = (*UV, "pytest", "-q", "-p", "no:cacheprovider")
SEMGREP = (
    *UV,
    "semgrep",
    "scan",
    "--config",
    "tools/semgrep.yml",
    "--error",
    "--metrics=off",
    "--disable-version-check",
    "--quiet",
)
GITLEAKS = (".venv/bin/gitleaks", "git", "--redact", "--no-banner", ".")
DEVELOPMENT = "git+https://github.com/djdk-inc/development@6c1953a71aa07bc1b2a33bb1def378b1ba953217"
MIRROR = (
    "sh",
    "-c",
    "command -v mirror >/dev/null || { echo 'mirror not installed: uv tool install --force "
    f"{DEVELOPMENT}'; exit 1; }}; exec mirror check .",
)
PINS = (
    "sh",
    "-c",
    "command -v mirror >/dev/null || { echo 'mirror not installed: uv tool install --force "
    f"{DEVELOPMENT}'; exit 1; }}; exec mirror pins .",
)
FRLINT = (
    "sh",
    "-c",
    "command -v frlint >/dev/null || { echo 'frlint not installed: uv tool install --force "
    f"{DEVELOPMENT}'; exit 1; }}; exec frlint PRODUCT.md",
)
PUSHED = LOG_DIR / "pushed.txt"
FRGROUP = (
    "sh",
    "-c",
    "command -v frgroup >/dev/null || { echo 'frgroup not installed: uv tool install --force "
    f"{DEVELOPMENT}'; exit 1; }}; "
    "if [ -s work/gate/pushed.txt ]; then exec frgroup --stdin <work/gate/pushed.txt; else exec frgroup; fi",
)
TESTS_REPORT = "work/gate/tests-report.json"
CONFORMANCE_REPORT = "work/gate/conformance-report.json"
ACCEPTANCE = "tests/conformance/test_fr_acceptance.py::test_fr_acceptance_node_passes"
STEP_ENV = {
    "SEMGREP_SETTINGS_FILE": "work/semgrep/settings.yml",
    "SEMGREP_LOG_FILE": "work/semgrep/semgrep.log",
    "SEMGREP_VERSION_CACHE_PATH": "work/semgrep/version",
}


@dataclass(frozen=True)
class Step:
    name: str
    cmd: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Plan:
    changed: tuple[str, ...]
    selection: str
    steps: tuple[Step, ...]
    after: tuple[Step, ...]


@dataclass(frozen=True)
class Result:
    step: Step
    code: int
    seconds: float
    log: Path


SETUP = (
    Step("sync", ("uv", "sync", "--locked", "--quiet")),
    Step("setup", (*UV, "python", "scripts/setup.py", "--binaries")),
)


def git(args: list[str]) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line]


def default_base() -> str:
    try:
        return git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"]).strip() or "origin/main"
    except RuntimeError:
        return "origin/main"


def pushed_ranges(stdin: str, default: str) -> list[tuple[str, str]] | None:
    ranges: list[tuple[str, str]] = []
    for line in lines(stdin):
        parts = line.split()
        if len(parts) != 4:
            return None
        local, remote = parts[1], parts[3]
        if NULL_SHA.match(local):
            continue
        ranges.append((default if NULL_SHA.match(remote) else remote, local))
    return ranges


def changed_files(ranges: list[tuple[str, str]] | None) -> tuple[str, ...] | None:
    if ranges is None:
        return None
    try:
        committed = [path for base, head in ranges for path in lines(git(["diff", "--name-only", f"{base}...{head}"]))]
    except RuntimeError:
        return None
    working = lines(git(["diff", "--name-only", "HEAD"]))
    untracked = lines(git(["ls-files", "--others", "--exclude-standard"]))
    return tuple(sorted({*committed, *working, *untracked}))


def test_files(root: Path) -> list[str]:
    return sorted(
        str(path.relative_to(root))
        for path in (root / "tests").rglob("test_*.py")
        if not str(path.relative_to(root)).startswith("tests/conformance/")
    )


def reporting(report: str | None) -> tuple[tuple[str, str], ...]:
    return (("MEDBOT_TEST_REPORT", report),) if report else ()


def suite(files: list[str], report: str | None = None) -> tuple[tuple[Step, ...], tuple[Step, ...]]:
    parallel = [f for f in files if not BUDGET.search(f)]
    serial = [f for f in files if BUDGET.search(f)]
    tests = Step("tests", (*PYTEST, "-n", "auto", "--dist", "worksteal", *parallel), reporting(report))
    steps = (tests,) if parallel else ()
    after = (Step("budget-tests", (*PYTEST, *serial)),) if serial else ()
    return steps, after


def lint(paths: list[str]) -> Step:
    targets = " ".join(paths) or "."
    return Step(
        "lint", ("sh", "-c", f"uv run --frozen ruff check {targets} && uv run --frozen ruff format --check {targets}")
    )


def plan_for(changed: tuple[str, ...] | None, full: bool, root: Path = ROOT) -> Plan:
    if changed is None or full:
        return full_plan(changed or ())
    live = [path for path in changed if not DOCS.search(path)]
    if not live:
        if "PRODUCT.md" in changed:
            return Plan(changed, "documents", (Step("frlint", FRLINT), Step("frgroup", FRGROUP)), ())
        return Plan(changed, "none", (), ())
    if any(not (TEST_FILE.search(path) or EVALS.search(path)) for path in live):
        return full_plan(changed)
    tests = [path for path in live if TEST_FILE.search(path) and (root / path).is_file()]
    python = [path for path in live if path.endswith(".py") and (root / path).is_file()]
    steps: list[Step] = [
        Step("check", (*UV, "python", "scripts/check.py")),
        lint(python),
        Step("pyright", (*UV, "pyright")),
        Step("ast-grep", (*UV, "ast-grep", "scan", *python)),
        Step("conformance", (*PYTEST, "-n", "auto", "tests/conformance")),
        Step("gitleaks", GITLEAKS),
    ]
    if python:
        steps.append(Step("semgrep", (*SEMGREP, *python)))
    if "PRODUCT.md" in changed:
        steps.append(Step("frlint", FRLINT))
    steps.append(Step("frgroup", FRGROUP))
    tested, after = suite(tests)
    steps.extend(tested)
    if any(EVALS.search(path) for path in live):
        steps.append(Step("evals", (*UV, "python", "evals/run.py")))
    return Plan(changed, "partial", tuple(steps), after)


def full_plan(changed: tuple[str, ...]) -> Plan:
    tested, after = suite(test_files(ROOT), TESTS_REPORT)
    reports = [*([TESTS_REPORT] if tested else []), CONFORMANCE_REPORT]
    conformance = (*PYTEST, "-n", "auto", "--deselect", f"{ACCEPTANCE}[", "tests/conformance")
    acceptance = Step("acceptance", (*PYTEST, ACCEPTANCE), (("MEDBOT_ACCEPTANCE_REPORTS", os.pathsep.join(reports)),))
    steps = (
        Step("check", (*UV, "python", "scripts/check.py")),
        lint([]),
        Step("pyright", (*UV, "pyright")),
        Step("ast-grep", (*UV, "ast-grep", "scan")),
        Step("conformance", conformance, reporting(CONFORMANCE_REPORT)),
        *tested,
        Step("evals", (*UV, "python", "evals/run.py")),
        Step("lock", ("uv", "lock", "--check")),
        Step("mirror", MIRROR),
        Step("pins", PINS),
        Step("frlint", FRLINT),
        Step("frgroup", FRGROUP),
        Step("gitleaks", GITLEAKS),
        Step("semgrep", SEMGREP),
        Step("audit", (*UV, "python", "scripts/audit.py")),
        Step("zizmor", (*UV, "zizmor", "--offline", ".github/workflows")),
    )
    return Plan(changed, "full", steps, (acceptance, *after))


def shown(step: Step) -> str:
    env = " ".join(f"{key}={value}" for key, value in step.env)
    return f"{env + ' ' if env else ''}{' '.join(step.cmd)}"


def describe(plan: Plan) -> None:
    sys.stdout.write(f"{len(plan.changed)} changed files\nselection: {plan.selection}\n")
    if plan.selection == "none":
        sys.stdout.write("  nothing to run (documents only)\n")
    else:
        for step in SETUP:
            sys.stdout.write(f"  first:      {step.name} — {' '.join(step.cmd)}\n")
    for step in plan.steps:
        sys.stdout.write(f"  concurrent: {step.name} — {shown(step)}\n")
    for step in plan.after:
        sys.stdout.write(f"  after:      {step.name} — {shown(step)}\n")
    sys.stdout.flush()


def execute(step: Step, run_id: str = "") -> Result:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_DIR / f"{step.name}.log"
    env = {**os.environ, **STEP_ENV, "MEDBOT_GATE_RUN": run_id, **dict(step.env)}
    started = time.monotonic()
    with log.open("w", encoding="utf-8") as handle:
        code = subprocess.run(
            step.cmd, cwd=ROOT, env=env, stdout=handle, stderr=subprocess.STDOUT, check=False
        ).returncode
    seconds = time.monotonic() - started
    sys.stdout.write(f"{'PASS' if code == 0 else 'FAIL'}  {step.name:<13} {seconds:6.1f}s  {log.relative_to(ROOT)}\n")
    sys.stdout.flush()
    return Result(step, code, seconds, log)


def budget_seconds() -> float:
    data = tomllib.loads((ROOT / "budgets.toml").read_text(encoding="utf-8"))
    return float(data["gate"]["full_seconds"])


def run_steps(plan: Plan) -> list[Result]:
    if plan.selection == "none":
        return []
    run_id = uuid.uuid4().hex
    for report in (TESTS_REPORT, CONFORMANCE_REPORT):
        (ROOT / report).unlink(missing_ok=True)
    results: list[Result] = []
    for step in SETUP:
        results.append(execute(step, run_id))
        if results[-1].code != 0:
            return results
    with ThreadPoolExecutor(max_workers=max(1, len(plan.steps))) as pool:
        results.extend(pool.map(execute, plan.steps, [run_id] * len(plan.steps)))
    results.extend(execute(step, run_id) for step in plan.after)
    return results


def run_gate(plan: Plan) -> bool:
    describe(plan)
    started = time.monotonic()
    results = run_steps(plan)
    wall = time.monotonic() - started
    failed = [result for result in results if result.code != 0]
    for result in failed:
        tail = "\n".join(result.log.read_text(encoding="utf-8").splitlines()[-25:])
        sys.stdout.write(f"--- {result.step.name} ({result.log.relative_to(ROOT)})\n{tail}\n")
    over = plan.selection == "full" and wall > budget_seconds()
    if over:
        sys.stdout.write(f"FAIL  budget gate.full_seconds: {wall:.1f}s > {budget_seconds():.0f}s (budgets.toml)\n")
    green = not failed and not over
    passed = len(results) - len(failed)
    named = f" (failed: {', '.join(result.step.name for result in failed)})" if failed else ""
    sys.stdout.write(f"gate {'GREEN' if green else 'RED'}: {passed}/{len(results)} steps in {wall:.1f}s{named}\n")
    return green


def keep_pushed(stdin: str, record: Path = PUSHED) -> None:
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(stdin, encoding="utf-8")


def ranges_for(argv: list[str]) -> list[tuple[str, str]] | None:
    default = default_base()
    keep_pushed("")
    if "--pre-push" in argv:
        stdin = "" if sys.stdin.isatty() else sys.stdin.read()
        keep_pushed(stdin)
        return pushed_ranges(stdin, default) if stdin.strip() else [(default, "HEAD")]
    base = argv[argv.index("--base") + 1] if "--base" in argv else os.environ.get("GATE_BASE", default)
    return [(base, "HEAD")]


def main(argv: list[str]) -> int:
    plan = plan_for(changed_files(ranges_for(argv)), "--full" in argv)
    if "--dry-run" in argv:
        describe(plan)
        return 0
    return 0 if run_gate(plan) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
