import json
import sys
from pathlib import Path
from typing import cast

sys.path.insert(0, "src/python")
sys.path.insert(0, ".")

from cases import CASES
from main import project_name


def main() -> None:
    baseline = cast(dict[str, list[str]], json.loads(Path("evals/baseline.json").read_text(encoding="utf-8")))
    results: list[dict[str, str | bool]] = []
    for case in CASES:
        actual = project_name() if case.input == "project_name" else ""
        results.append({"id": case.id, "pass": actual == case.expected, "expected": case.expected, "actual": actual})
    passing = [str(item["id"]) for item in results if item["pass"]]
    regressions = [item for item in baseline["passing"] if item not in passing]
    failures = [item for item in results if not item["pass"]]
    work = Path("work")
    work.mkdir(parents=True, exist_ok=True)
    payload = {"passing": passing, "failures": failures}
    (work / "evals.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if regressions or failures:
        sys.stderr.write(f"evals failed: failures={[item['id'] for item in failures]} regressions={regressions}\n")
        raise SystemExit(1)
    sys.stdout.write(f"evals passed: {len(passing)}/{len(results)} cases\n")


if __name__ == "__main__":
    main()
