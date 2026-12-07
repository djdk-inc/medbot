import json
import sys
import tomllib
from pathlib import Path


def main() -> None:
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    dist = Path("dist")
    dist.mkdir(parents=True, exist_ok=True)
    payload = {"name": project["name"], "version": project["version"]}
    (dist / "build-info.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(f"built {payload['name']} {payload['version']} -> dist/build-info.json\n")


if __name__ == "__main__":
    main()
