from scripts.gate import plan_for, pushed_ranges

NULL = "0" * 40


def names(changed: tuple[str, ...] | None, full: bool = False) -> tuple[str, list[str]]:
    plan = plan_for(changed, full)
    return plan.selection, [step.name for step in (*plan.steps, *plan.after)]


def test_documents_only_runs_the_supply_chain_checks() -> None:
    assert names(("README.md", "docs/notes.md", "LICENSE")) == ("documents", ["mirror", "pins"])


def test_every_push_runs_mirror_check_and_mirror_pins() -> None:
    for changed in (("README.md",), ("PRODUCT.md",), ("tests/e2e/test_smoke.py",), ("src/python/medbot/cli.py",)):
        selection, steps = names(changed)
        assert {"mirror", "pins"} <= set(steps), selection


def test_app_source_runs_the_full_suite() -> None:
    selection, steps = names(("src/python/medbot/cli.py",))
    assert selection == "full"
    assert {"check", "lint", "pyright", "ast-grep", "conformance", "tests", "evals"} <= set(steps)
    assert {"lock", "mirror", "pins", "gitleaks", "semgrep", "audit", "zizmor"} <= set(steps)


def test_one_test_file_runs_that_file() -> None:
    plan = plan_for(("tests/e2e/test_smoke.py",), False)
    assert plan.selection == "partial"
    tests = next(step for step in plan.steps if step.name == "tests")
    assert tests.cmd[-1] == "tests/e2e/test_smoke.py"


def test_an_unclassified_path_fails_closed_to_full() -> None:
    assert names(("some/new/thing.cfg",))[0] == "full"
    assert names((".github/workflows/ci.yml",))[0] == "full"
    assert names(("tests/conftest.py",))[0] == "full"


def test_an_unknown_base_fails_closed_to_full() -> None:
    assert names(None)[0] == "full"


def test_full_flag_always_runs_the_typecheck() -> None:
    assert "pyright" in names((), full=True)[1]


def test_the_base_is_the_remote_sha_from_the_hook_stdin() -> None:
    line = f"refs/heads/work/x {'a' * 40} refs/heads/work/x {'b' * 40}\n"
    assert pushed_ranges(line, "origin/main") == [("b" * 40, "a" * 40)]


def test_a_new_branch_is_measured_against_the_default_branch() -> None:
    line = f"refs/heads/work/x {'a' * 40} refs/heads/work/x {NULL}\n"
    assert pushed_ranges(line, "origin/main") == [("origin/main", "a" * 40)]


def test_land_pushing_main_is_gated_not_refused() -> None:
    line = f"refs/heads/main {'a' * 40} refs/heads/main {'b' * 40}\n"
    assert pushed_ranges(line, "origin/main") == [("b" * 40, "a" * 40)]


def test_a_deleted_branch_has_nothing_to_gate() -> None:
    assert pushed_ranges(f"(delete) {NULL} refs/heads/work/x {'b' * 40}\n", "origin/main") == []


def test_unreadable_stdin_fails_closed() -> None:
    assert pushed_ranges("garbage\n", "origin/main") is None
    assert names(None)[0] == "full"


def test_a_product_change_runs_the_fr_contract_check() -> None:
    assert "frlint" in names(("PRODUCT.md",))[1]
    assert "frlint" in names(("src/python/main.py",))[1]
