import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FENCE = re.compile(r"^```.*?^```", flags=re.MULTILINE | re.DOTALL)
FR_BLOCK = re.compile(r"^#{2,4} (FR-\d+)\b(.*?)(?=^#{1,4} |\Z)", flags=re.MULTILINE | re.DOTALL)
DONE = re.compile(r"\*\*Status:\*\*\s*done\b", flags=re.IGNORECASE)


def shipped_frs(product: str) -> list[str]:
    return [fr for fr, body in FR_BLOCK.findall(FENCE.sub("", product)) if DONE.search(body)]


def evidence() -> str:
    files = [*(ROOT / "tests").rglob("*.py"), *(ROOT / "evals").rglob("*.py")]
    return "\n".join(path.read_text(encoding="utf-8") for path in files if path.parent.name != "conformance")


def test_every_shipped_fr_is_named_by_a_test_or_eval() -> None:
    frs = shipped_frs((ROOT / "PRODUCT.md").read_text(encoding="utf-8"))
    corpus = evidence()
    uncovered = [fr for fr in frs if fr not in corpus]
    sys.stdout.write(f"FR coverage: {len(frs) - len(uncovered)}/{len(frs)} shipped FRs named by a test or eval\n")
    assert uncovered == [], f"shipped FRs no test or eval names: {uncovered}"


def test_the_parser_sees_shipped_frs_and_skips_examples() -> None:
    sample = "```md\n### FR-000: example\n- **Status:** done\n```\n\n### FR-001: real\n\n- **Status:** done\n"
    sample += "\n### FR-002: later\n\n- **Status:** proposed\n"
    assert shipped_frs(sample) == ["FR-001"]
