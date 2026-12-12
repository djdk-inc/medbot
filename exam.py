from pathlib import Path

from inspect_ai import Task, task

import examkit as k
from traces import TRACE, TRACES

ROOT = Path(__file__).parent
ORACLES = k.dataset_oracles(ROOT / "samples.jsonl", ROOT / "fixtures.sh", TRACE)


@task
def medbot_phase2() -> Task:
    return k.exam("medbot_phase2", ORACLES, ROOT, TRACES)


if __name__ == "__main__":
    k.cli(medbot_phase2, ORACLES, ROOT)()
