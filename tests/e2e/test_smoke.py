import json
import re
import subprocess
import sys
from pathlib import Path


def test_placeholder_end_to_end_built_project_reports_name_and_version() -> None:
    subprocess.run([sys.executable, "scripts/build.py"], check=True)
    info = json.loads(Path("dist/build-info.json").read_text(encoding="utf-8"))
    assert info["name"] == "template-py"
    assert re.match(r"^\d+\.\d+\.\d+$", info["version"])
    assert Path("src/python/main.py").exists()
