import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent.parent
DEVTOOLS = "djdk-inc/template-py@31d049c0b593d65a7ad84374750971a1ccf00a09#subdirectory=devtools"


def commands(event: str, matcher: str | None = None) -> list[str]:
    settings = cast(dict[str, Any], json.loads((ROOT / ".claude" / "settings.json").read_text()))
    groups = cast(list[dict[str, Any]], settings["hooks"].get(event, []))
    return [
        str(h["command"])
        for g in groups
        if matcher is None or g.get("matcher") == matcher
        for h in cast(list[dict[str, Any]], g["hooks"])
    ]


def run(event: str, payload: dict[str, Any]) -> str:
    autonomy = shutil.which("autonomy")
    assert autonomy, (
        "autonomy is not installed: uv tool install "
        "git+https://github.com/djdk-inc/template-py@31d049c0b593d65a7ad84374750971a1ccf00a09#subdirectory=devtools"
    )
    result = subprocess.run(
        [autonomy, "hook", event], input=json.dumps(payload), capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_sessions_hold_go_no_go_endings_and_settled_questions() -> None:
    assert "autonomy hook stop" in commands("Stop")
    assert "autonomy hook ask" in commands("PreToolUse", "AskUserQuestion")
    assert any("uv tool install" in c and DEVTOOLS in c for c in commands("SessionStart"))


def test_a_go_no_go_ending_is_held_and_a_real_blocker_passes() -> None:
    assert '"block"' in run("stop", {"last_assistant_message": "Tests pass.\n\nShould I push the branch?"})
    assert run("stop", {"last_assistant_message": "NEEDS DAVID: approve the charge?"}) == ""


def test_a_recommended_option_is_taken_without_asking() -> None:
    ask = {
        "questions": [{"question": "Which store?", "options": [{"label": "JSONL (Recommended)"}, {"label": "SQLite"}]}]
    }
    assert '"deny"' in run("ask", {"tool_input": ask})
