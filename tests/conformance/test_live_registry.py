import re
from pathlib import Path

from medbot import live

ROOT = Path(__file__).resolve().parent.parent.parent
BLOCK = re.compile(r"^### (FR-\d+):(.*?)(?=^#{1,3} |\Z)", flags=re.MULTILINE | re.DOTALL)
DONE = re.compile(r"^- \*\*Status:\*\* done\b", flags=re.MULTILINE)


def done_frs() -> set[str]:
    product = (ROOT / "PRODUCT.md").read_text(encoding="utf-8")
    return {fr for fr, body in BLOCK.findall(product) if DONE.search(body)}


def test_fr22_every_done_fr_has_a_read_step_or_a_stated_reason() -> None:
    missing = {fr for fr in done_frs() if fr not in live.REGISTRY and not live.NOT_READ.get(fr, "").strip()}
    assert not missing, f"done FRs with no live read step and no reason in live.NOT_READ: {sorted(missing)}"
    assert not set(live.REGISTRY) & set(live.NOT_READ)
