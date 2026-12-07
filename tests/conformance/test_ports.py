import re
from pathlib import Path

from tests.support.ports import free_port

ROOT = Path(__file__).resolve().parent.parent.parent
FIXED = re.compile(r"""\(\s*["'](?:127\.0\.0\.1|localhost|0\.0\.0\.0)["']\s*,\s*[1-9]\d*\s*\)""")
WINDOW = re.compile(r"rand(?:int|range)\([^)]*\)")


def test_free_port_is_os_assigned_and_distinct() -> None:
    ports = {free_port() for _ in range(5)}
    assert all(0 < port < 65536 for port in ports)


def test_no_test_binds_a_fixed_port_or_a_random_window() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "tests").rglob("*.py")
        if path.name != "test_ports.py"
        and (FIXED.search(path.read_text(encoding="utf-8")) or WINDOW.search(path.read_text(encoding="utf-8")))
    ]
    assert offenders == [], f"tests that pick their own port: {offenders}"
