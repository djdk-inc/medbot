import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Options:
    register: str | None = None
    remove: bool = False
    batch: list[str] = field(default_factory=list[str])


def git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed\n{result.stderr.strip()}")
    return result.stdout.strip()


def run_gate(cwd: Path, base: str) -> None:
    result = subprocess.run(["uv", "run", "python", "scripts/gate.py", "--base", base], cwd=cwd, check=False)
    if result.returncode != 0:
        raise SystemExit(f"gate failed on the merged tree (scripts/gate.py --base {base} exited {result.returncode})")


def push_verified(main_root: Path) -> None:
    git(["push", "origin", "main"], main_root)
    remote_parts = git(["ls-remote", "origin", "refs/heads/main"], main_root).split()
    remote = remote_parts[0] if remote_parts else "(none)"
    local = git(["rev-parse", "HEAD"], main_root)
    if remote != local:
        raise SystemExit(f"push did not land: remote main is {remote}, local is {local}")


def parse_args(argv: list[str]) -> Options:
    options = Options()
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--register":
            if index + 1 >= len(argv):
                raise SystemExit("--register needs a file path")
            options.register = argv[index + 1]
            index += 2
        elif arg == "--remove":
            options.remove = True
            index += 1
        elif arg == "--batch":
            options.batch = argv[index + 1 :]
            if not options.batch:
                raise SystemExit("--batch needs one or more branches")
            break
        else:
            raise SystemExit(f"unknown argument: {arg}")
    return options


def insert_register(main_root: Path, register_path: str) -> None:
    product_path = main_root / "PRODUCT.md"
    product = product_path.read_text(encoding="utf-8")
    if re.search(r"^<{7}|^>{7}", product, flags=re.MULTILINE):
        raise SystemExit("PRODUCT.md contains merge-conflict markers; fix it before landing")
    numbers = [int(match.group(1)) for match in re.finditer(r"^### FR-(\d+):", product, flags=re.MULTILINE)]
    label = f"FR-{max(numbers, default=0) + 1:03d}"
    block = Path(register_path).read_text(encoding="utf-8").strip()
    if "FR-NNN" not in block:
        raise SystemExit("the register file must contain FR-NNN where the allocated number goes")
    queue_at = product.find("### Queue")
    if queue_at < 0:
        raise SystemExit("PRODUCT.md has no ### Queue section")
    rest = product[queue_at:]
    next_heading = rest.find("\n## ", 1)
    insert_at = len(product) if next_heading < 0 else queue_at + next_heading
    tail = product[insert_at:]
    updated = product[:insert_at].rstrip() + f"\n\n{block.replace('FR-NNN', label)}\n"
    if tail:
        updated += f"\n{tail.lstrip()}"
    if not updated.endswith("\n"):
        updated += "\n"
    product_path.write_text(updated, encoding="utf-8")
    git(["add", "PRODUCT.md"], main_root)
    git(["commit", "-m", f"land: register {label}"], main_root)
    sys.stdout.write(f"registered {label} in PRODUCT.md\n")


def common_dir(root: Path) -> Path:
    raw = Path(git(["rev-parse", "--git-common-dir"], root))
    return raw if raw.is_absolute() else (root / raw).resolve()


def stack(main_root: Path, branch: str) -> None:
    commits = git(
        ["rev-list", "--reverse", "--no-merges", "--cherry-pick", "--right-only", f"HEAD...{branch}"], main_root
    ).split()
    sys.stdout.write(f"stacking {branch}: {len(commits)} commits\n")
    if not commits:
        return
    pick = subprocess.run(["git", "cherry-pick", *commits], cwd=main_root, capture_output=True, text=True, check=False)
    if pick.returncode != 0:
        conflicts = git(["diff", "--name-only", "--diff-filter=U"], main_root).replace("\n", ", ")
        subprocess.run(["git", "cherry-pick", "--abort"], cwd=main_root, capture_output=True, check=False)
        raise SystemExit(
            f"{branch} conflicts with the batch in {conflicts or 'an empty pick'}; "
            "land the rest, or resolve on the merged tree"
        )


def land_batch(branches: list[str]) -> None:
    main_root = Path(git(["rev-parse", "--show-toplevel"], Path.cwd()))
    common = common_dir(main_root)
    if common.parent != main_root:
        raise SystemExit("--batch runs from the main worktree")
    if git(["status", "--porcelain"], main_root):
        raise SystemExit("the main worktree is dirty: landing needs it clean")
    lock_dir = common / "land.lock"
    if lock_dir.exists():
        raise SystemExit(f"another landing holds {lock_dir}; if it is stale, remove it and retry")
    lock_dir.mkdir()
    try:
        has_origin = "origin" in git(["remote"], main_root).splitlines()
        if has_origin:
            git(["fetch", "origin"], main_root)
        git(["checkout", "main"], main_root)
        if has_origin:
            git(["merge", "--ff-only", "origin/main"], main_root)
        before = git(["rev-parse", "HEAD"], main_root)
        try:
            for branch in branches:
                stack(main_root, branch)
            run_gate(main_root, before)
        except SystemExit:
            git(["reset", "--hard", before], main_root)
            raise
        if has_origin:
            push_verified(main_root)
        verified = " (push verified by read-back)" if has_origin else ""
        sys.stdout.write(f"landed {len(branches)} branches as one batch{verified}\n")
    finally:
        shutil.rmtree(lock_dir, ignore_errors=True)


def main() -> None:
    options = parse_args(sys.argv[1:])
    if options.batch:
        if options.register is not None or options.remove:
            raise SystemExit("--batch takes no --register or --remove")
        land_batch(options.batch)
        return
    work_root = Path(git(["rev-parse", "--show-toplevel"], Path.cwd()))
    branch = git(["branch", "--show-current"], work_root)
    if not branch.startswith("work/"):
        raise SystemExit(f"land runs from a work/* branch, not {branch or '(detached HEAD)'}")
    if git(["status", "--porcelain"], work_root):
        raise SystemExit("the workstream worktree is dirty: commit its changes first")
    raw_common = git(["rev-parse", "--git-common-dir"], work_root)
    common = Path(raw_common)
    if not common.is_absolute():
        common = (work_root / common).resolve()
    main_root = common.parent
    if main_root == work_root:
        raise SystemExit("this is the main worktree; land runs from the workstream worktree")
    if git(["status", "--porcelain"], main_root):
        raise SystemExit("the main worktree is dirty: landing needs it clean")
    lock_dir = common / "land.lock"
    if lock_dir.exists():
        raise SystemExit(f"another landing holds {lock_dir}; if it is stale, remove it and retry")
    lock_dir.mkdir()
    try:
        has_origin = "origin" in git(["remote"], main_root).splitlines()
        if has_origin:
            git(["fetch", "origin"], main_root)
        git(["checkout", "main"], main_root)
        if has_origin:
            git(["merge", "--ff-only", "origin/main"], main_root)
        before = git(["rev-parse", "HEAD"], main_root)
        rebase = subprocess.run(["git", "rebase", "main"], cwd=work_root, capture_output=True, text=True, check=False)
        if rebase.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"], cwd=work_root, capture_output=True, check=False)
            raise SystemExit(
                "rebase onto main conflicted; the conflict is the workstream's to resolve in its own worktree\n"
                + rebase.stderr.strip()
            )
        git(["merge", "--ff-only", branch], main_root)
        try:
            if options.register is not None:
                insert_register(main_root, options.register)
            run_gate(main_root, before)
        except SystemExit:
            git(["reset", "--hard", before], main_root)
            raise
        if has_origin:
            push_verified(main_root)
        sys.stdout.write(f"landed {branch} on main{' (push verified by read-back)' if has_origin else ''}\n")
        if options.remove:
            git(["worktree", "remove", str(work_root)], main_root)
            git(["branch", "-d", branch], main_root)
            sys.stdout.write(f"removed worktree {work_root} and branch {branch}\n")
    finally:
        shutil.rmtree(lock_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
