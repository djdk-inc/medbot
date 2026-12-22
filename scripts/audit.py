import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "work" / "runtime-requirements.txt"
IGNORED = {"CVE-2026-137940": "pillow has no fixed release yet; drop this when one ships"}


def main() -> None:
    REQUIREMENTS.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements-txt",
            "--quiet",
            "-o",
            str(REQUIREMENTS),
        ],
        cwd=ROOT,
        check=True,
    )
    pinned = [line for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines() if "==" in line]
    if not pinned:
        sys.stdout.write("audit passed: no runtime dependencies\n")
        return
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip_audit",
            "--disable-pip",
            "--no-deps",
            "--progress-spinner",
            "off",
            *(f"--ignore-vuln={vuln}" for vuln in IGNORED),
            "-r",
            str(REQUIREMENTS),
        ],
        cwd=ROOT,
        check=False,
    )
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
