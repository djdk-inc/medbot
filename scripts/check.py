import sys
import tomllib
from pathlib import Path

ROOTS = ["src", "tests", "evals", "scripts"]
BANNED_SUFFIXES = (".js", ".mjs", ".cjs", ".ts")


def main() -> None:
    failures: list[str] = []
    for root in ROOTS:
        for path in sorted(Path(root).rglob("*")):
            if path.is_file() and path.name.endswith(BANNED_SUFFIXES):
                failures.append(str(path))
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version:
        failures.append("pyproject.toml: version missing")
    if failures:
        sys.stderr.write("check failed:\n" + "\n".join(f"- {item}" for item in failures) + "\n")
        raise SystemExit(1)
    sys.stdout.write("check passed: Python only, version present in pyproject.toml\n")


if __name__ == "__main__":
    main()
