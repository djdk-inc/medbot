import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TODAY = "2026-12-07"

PROFILE = """
[person]
name = "Alex Sample"

[fsa]
administrator = "Example FSA Co"
plan_year_start = "2026-01-01"
plan_year_end = "2026-12-31"
runout_days = 90
card_last4 = ["4242"]
status_senders = ["claims@fsa.example.com"]

[[provider]]
name = "Bright Smile Dental"
category = "dental"
aliases = ["BRIGHT SMILE DENT"]

[[provider]]
name = "Elm Street Primary Care"
category = "medical"
aliases = ["ELM ST PRIMARY"]

[[provider]]
name = "Glow Aesthetics"
category = "cosmetic"
aliases = ["GLOW AESTH"]
"""

CHARGES = """date,amount,merchant,card_last4,txn_id
2026-09-02,180.00,BRIGHT SMILE DENT,1111,t1
2026-09-10,45.00,ELM ST PRIMARY,4242,t2
2026-10-01,60.00,ELM ST PRIMARY,1111,t3
2026-10-05,250.00,GLOW AESTH,1111,t4
2026-10-07,82.13,WHOLE FOODS MKT,1111,t5
2026-11-20,32.50,CVS PHARMACY 0042,1111,t6
"""

MESSAGES = [
    {
        "id": "m1",
        "date": "2026-09-20",
        "from": "eob@insurer.example.com",
        "subject": "Your Explanation of Benefits is ready",
        "body": "Provider: Bright Smile Dental\nDate of service: 2026-09-02\nPatient responsibility: $180.00\n",
    },
    {
        "id": "m2",
        "date": "2026-10-15",
        "from": "eob@insurer.example.com",
        "subject": "Your Explanation of Benefits is ready",
        "body": "Provider: Elm Street Primary Care\nDate of service: 2026-10-01\nPatient responsibility: $75.00\n",
    },
    {
        "id": "m3",
        "date": "2026-10-05",
        "from": "front-desk@glow.example.com",
        "subject": "Your receipt from Glow Aesthetics",
        "body": "Provider: Glow Aesthetics\nService: cosmetic botox treatment\n"
        "Date of service: 2026-10-05\nAmount paid: $250.00\n",
    },
]

CONFIRMATION = {
    "id": "m4",
    "date": "2026-12-08",
    "from": "claims@fsa.example.com",
    "subject": "We received your claim",
    "body": "Claim received.\nDate of service: 2026-09-02\nClaim amount: $180.00\n",
}

PAID = {
    "id": "m5",
    "date": "2026-12-12",
    "from": "claims@fsa.example.com",
    "subject": "Your claim was approved",
    "body": "Your claim has been approved and reimbursed.\nDate of service: 2026-09-02\nAmount reimbursed: $180.00\n",
}


def build_home(home: Path) -> Path:
    (home / "charges").mkdir(parents=True)
    (home / "mail").mkdir()
    (home / "profile.toml").write_text(PROFILE, encoding="utf-8")
    (home / "charges" / "card.csv").write_text(CHARGES, encoding="utf-8")
    write_messages(home, MESSAGES)
    return home


def write_messages(home: Path, messages: list[dict[str, str]]) -> None:
    lines = "".join(json.dumps(message) + "\n" for message in messages)
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(lines)


def medbot(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "MEDBOT_HOME": str(home), "PYTHONPATH": str(ROOT / "src" / "python")}
    return subprocess.run(
        [sys.executable, "-m", "medbot", *args], capture_output=True, text=True, env=env, cwd=ROOT, check=False
    )


def ok(home: Path, *args: str) -> str:
    result = medbot(home, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return result.stdout


def last_json(home: Path, *args: str) -> dict[str, object]:
    return json.loads(ok(home, *args).strip().splitlines()[-1])


def ledger(home: Path) -> list[dict[str, object]]:
    path = home / "ledger.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
