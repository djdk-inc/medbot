import hashlib
import platform
import shutil
import subprocess
import sys
import tarfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / ".venv" / "bin"
DOWNLOADS = ROOT / "work" / "setup"
MANIFEST = ROOT / "tools" / "binaries.toml"


@dataclass(frozen=True)
class Binary:
    name: str
    version: str
    asset_url: str
    asset: str
    checksums_url: str


def platform_key() -> str:
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "arm64" if sys.platform == "darwin" else "aarch64"}.get(machine, machine)
    return f"{sys.platform}-{arch}"


def binaries() -> list[Binary]:
    key = platform_key()
    found: list[Binary] = []
    for name, spec in tomllib.loads(MANIFEST.read_text(encoding="utf-8")).items():
        version = str(spec["version"])
        assets: dict[str, str] = spec["assets"]
        if key not in assets:
            raise SystemExit(f"setup: {name} has no release asset for {key} in {MANIFEST.name}")
        base = str(spec["base"]).format(version=version)
        asset = assets[key].format(version=version)
        checksums = str(spec["checksums"]).format(version=version)
        found.append(Binary(name, version, f"{base}/{asset}", asset, f"{base}/{checksums}"))
    return found


def installed_version(binary: Binary) -> bool:
    path = BIN / binary.name
    if not path.exists():
        return False
    result = subprocess.run([str(path), "--version"], capture_output=True, text=True, check=False)
    return binary.version in result.stdout + result.stderr


def download(url: str, target: Path) -> None:
    subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(target), url], check=True)


def expected_sha256(checksums: Path, asset: str) -> str:
    for line in checksums.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == asset:
            return parts[0]
    raise SystemExit(f"setup: {asset} is not listed in {checksums.name}")


def install(binary: Binary) -> None:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    archive = DOWNLOADS / binary.asset
    checksums = DOWNLOADS / f"{binary.name}-{binary.version}-checksums.txt"
    download(binary.asset_url, archive)
    download(binary.checksums_url, checksums)
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != expected_sha256(checksums, binary.asset):
        raise SystemExit(f"setup: {binary.asset} failed its sha256 check")
    with tarfile.open(archive) as tar:
        member = next((m for m in tar.getmembers() if Path(m.name).name == binary.name and m.isfile()), None)
        if member is None:
            raise SystemExit(f"setup: {binary.asset} holds no {binary.name} binary")
        source = tar.extractfile(member)
        if source is None:
            raise SystemExit(f"setup: cannot read {binary.name} from {binary.asset}")
        target = BIN / binary.name
        with target.open("wb") as out:
            shutil.copyfileobj(source, out)
        target.chmod(0o755)
    archive.unlink()
    checksums.unlink()


def install_hooks() -> str:
    if not (ROOT / ".git").exists():
        return "hooks: skipped (not a git checkout)"
    subprocess.run([str(BIN / "lefthook"), "install"], cwd=ROOT, check=True, capture_output=True)
    return "hooks: lefthook installed"


def run(hooks: bool) -> list[str]:
    lines: list[str] = []
    for binary in binaries():
        if installed_version(binary):
            lines.append(f"{binary.name} {binary.version}: present")
        else:
            install(binary)
            lines.append(f"{binary.name} {binary.version}: installed into .venv/bin")
    if hooks:
        lines.append(install_hooks())
    return lines


def main() -> None:
    hook = "--hook" in sys.argv
    try:
        lines = run(hooks="--binaries" not in sys.argv)
    except (SystemExit, subprocess.CalledProcessError, OSError) as error:
        message = f"setup failed: {error}"
        if not hook:
            raise SystemExit(message) from error
        sys.stdout.write(f"{message}\nRun `uv run python scripts/setup.py` to see the full error.\n")
        return
    if not hook:
        sys.stdout.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
