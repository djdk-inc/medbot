import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def budget_names() -> list[str]:
    data = tomllib.loads((ROOT / "budgets.toml").read_text(encoding="utf-8"))
    return [f"{section}.{key}" for section, values in data.items() for key in dict(values)]


def test_every_budget_has_a_check() -> None:
    code = "\n".join(
        path.read_text(encoding="utf-8")
        for folder in ("scripts", "tests")
        for path in (ROOT / folder).rglob("*.py")
        if path.name != "test_budgets.py"
    )
    unchecked = [name for name in budget_names() if name.split(".")[-1] not in code or name not in code]
    assert unchecked == [], f"budgets no check reads: {unchecked}"
