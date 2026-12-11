import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

GATE: list[list[str]] = [
    ["uv", "run", "python", "scripts/check.py"],
    ["uv", "run", "ruff", "check", "."],
    ["uv", "run", "ruff", "format", "--check", "."],
    ["uv", "run", "pyright"],
    ["uv", "run", "ast-grep", "scan"],
    ["uv", "run", "pytest", "-x", "-q", "-n", "auto"],
    ["uv", "run", "python", "evals/run.py"],
]


@dataclass
class Options:
    bump: str = "patch"
    notes: str | None = None
    dry_run: bool = False


def git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed\n{result.stderr.strip()}")
    return result.stdout.strip()


def run(command: list[str], cwd: Path) -> None:
    result = subprocess.run(command, cwd=cwd, check=False)
    if result.returncode != 0:
        raise SystemExit(f"{' '.join(command)} exited {result.returncode}")


def parse_args(argv: list[str]) -> Options:
    options = Options()
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--bump":
            if index + 1 >= len(argv) or argv[index + 1] not in ("patch", "minor"):
                raise SystemExit("--bump takes patch or minor; x is a named release only the owner cuts")
            options.bump = argv[index + 1]
            index += 2
        elif arg == "--notes":
            if index + 1 >= len(argv):
                raise SystemExit("--notes needs a file path")
            options.notes = argv[index + 1]
            index += 2
        elif arg == "--dry-run":
            options.dry_run = True
            index += 1
        else:
            raise SystemExit(f"unknown argument: {arg}")
    return options


def remote_main(root: Path) -> str:
    parts = git(["ls-remote", "origin", "refs/heads/main"], root).split()
    return parts[0] if parts else "(none)"


def bump_version(root: Path, next_version: str) -> list[str]:
    pyproject = root / "pyproject.toml"
    raw = pyproject.read_text(encoding="utf-8")
    updated, count = re.subn(r'^version = "[^"]+"', f'version = "{next_version}"', raw, count=1, flags=re.MULTILINE)
    if count != 1:
        raise SystemExit("could not find the version line in pyproject.toml")
    pyproject.write_text(updated, encoding="utf-8")
    name = re.escape(str(tomllib.loads(updated)["project"]["name"]))
    lockfile = root / "uv.lock"
    pattern = rf'(\[\[package\]\]\nname = "{name}"\nversion = )"[^"]+"'
    relocked, count = re.subn(pattern, rf'\g<1>"{next_version}"', lockfile.read_text(encoding="utf-8"), count=1)
    if count != 1:
        raise SystemExit("could not find the project's own version in uv.lock")
    lockfile.write_text(relocked, encoding="utf-8")
    return ["pyproject.toml", "uv.lock"]


def main() -> None:
    options = parse_args(sys.argv[1:])
    root = Path(git(["rev-parse", "--show-toplevel"], Path.cwd()))
    branch = git(["branch", "--show-current"], root)
    if branch != "main":
        raise SystemExit(f"releases are cut from main, not {branch or '(detached HEAD)'}")
    if git(["status", "--porcelain"], root):
        raise SystemExit("working tree is dirty")
    has_origin = "origin" in git(["remote"], root).splitlines()
    if has_origin:
        git(["fetch", "origin"], root)
        local = git(["rev-parse", "HEAD"], root)
        if remote_main(root) != local:
            raise SystemExit(f"HEAD ({local}) differs from origin/main ({remote_main(root)}): land or pull first")
    pyproject = root / "pyproject.toml"
    raw = pyproject.read_text(encoding="utf-8")
    data = tomllib.loads(raw)
    name = str(data["project"]["name"])
    version = str(data["project"]["version"])
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise SystemExit(f"pyproject.toml version is not x.y.z: {version}")
    x, y, z = int(parts[0]), int(parts[1]), int(parts[2])
    next_version = f"{x}.{y + 1}.0" if options.bump == "minor" else f"{x}.{y}.{z + 1}"
    tag = f"v{next_version}"
    if git(["tag", "--list", tag], root):
        raise SystemExit(f"tag {tag} already exists locally")
    if has_origin and git(["ls-remote", "--tags", "origin", tag], root):
        raise SystemExit(f"tag {tag} already exists on origin")
    sys.stdout.write(f"release plan: {name} {version} -> {next_version} ({options.bump} bump), tag {tag}\n")
    if options.dry_run:
        sys.stdout.write("dry run: nothing bumped, built, or published\n")
        return
    changed = bump_version(root, next_version)
    run(["uv", "run", "python", "scripts/build.py"], root)
    for command in GATE:
        run(command, root)
    release_dir = root / "release"
    release_dir.mkdir(parents=True, exist_ok=True)
    archive_base = str(release_dir / f"{name}-{next_version}")
    artifact = Path(shutil.make_archive(archive_base, "zip", root_dir=root / "dist", base_dir="."))
    git(["add", *changed], root)
    git(["commit", "-m", f"release: {tag} ({options.bump})"], root)
    git(["tag", "-a", tag, "-m", tag], root)
    if has_origin:
        git(["push", "origin", "main"], root)
        git(["push", "origin", tag], root)
        local = git(["rev-parse", "HEAD"], root)
        if remote_main(root) != local:
            raise SystemExit(f"push did not land: remote main is {remote_main(root)}, local is {local}")
    gh_args = ["gh", "release", "create", tag, str(artifact), "--title", tag]
    if options.notes is not None:
        gh_args += ["--notes-file", options.notes]
    else:
        gh_args.append("--generate-notes")
    run(gh_args, root)
    view = subprocess.run(
        ["gh", "release", "view", tag, "--json", "url", "--jq", ".url"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if view.returncode != 0:
        raise SystemExit(f"release {tag} was created but could not be read back")
    sys.stdout.write(f"released {tag}: {view.stdout.strip()}\n")


if __name__ == "__main__":
    main()
