import json
import sys
from pathlib import Path
from typing import cast

sys.path.insert(0, "src/python")
sys.path.insert(0, ".")

from cases import CASES
from medbot.eligibility import final_class


def main() -> None:
    baseline = cast(dict[str, list[str]], json.loads(Path("evals/baseline.json").read_text(encoding="utf-8")))
    results: list[dict[str, str | bool]] = []
    for case in CASES:
        actual = final_class(case.merchant, case.category, case.document)
        results.append({"id": case.id, "pass": actual == case.expected, "expected": case.expected, "actual": actual})
    passing = [str(item["id"]) for item in results if item["pass"]]
    regressions = [item for item in baseline["passing"] if item not in passing]
    unsafe = [item["id"] for item in results if item["expected"] == "ineligible" and item["actual"] == "eligible"]
    failures = [item for item in results if not item["pass"]]
    work = Path("work")
    work.mkdir(parents=True, exist_ok=True)
    payload = {"passing": passing, "failures": failures, "ineligible_as_eligible": len(unsafe)}
    (work / "evals.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    summary = {"cases": len(results), "passing": len(passing), "ineligible_as_eligible": len(unsafe)}
    sys.stdout.write(json.dumps(summary) + "\n")
    if regressions or unsafe:
        sys.stderr.write(f"evals failed: unsafe={unsafe} regressions={regressions}\n")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
