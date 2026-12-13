import atexit
import json
import locale
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SOURCE = ROOT / "src" / "python"
FORK_SERVER = Path(__file__).resolve().parent / "medfork.py"
HEADER = struct.Struct("!I")
STATUS = struct.Struct("!i")


class ForkServer:
    def __init__(self) -> None:
        self.channel, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        env = {**os.environ, "PYTHONPATH": str(SOURCE)}
        self.process = subprocess.Popen(
            [sys.executable, str(FORK_SERVER), str(theirs.fileno())],
            cwd=ROOT,
            env=env,
            pass_fds=[theirs.fileno()],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        theirs.close()
        self.lock = threading.Lock()

    def run(self, args: Sequence[str], env: Mapping[str, str], cwd: Path, stdin: int, stdout: int, stderr: int) -> int:
        request = json.dumps({"args": list(args), "env": dict(env), "cwd": str(cwd)}).encode()
        with self.lock:
            socket.send_fds(self.channel, [HEADER.pack(len(request))], [stdin, stdout, stderr])
            self.channel.sendall(request)
            reply = b""
            while len(reply) < STATUS.size:
                chunk = self.channel.recv(STATUS.size - len(reply))
                if not chunk:
                    raise RuntimeError(f"medbot fork server exited with {self.process.wait()}")
                reply += chunk
        (code,) = STATUS.unpack(reply)
        return code

    def close(self) -> None:
        self.channel.close()
        self.process.wait(timeout=10)


SERVERS: dict[int, ForkServer] = {}


def server() -> ForkServer:
    found = SERVERS.get(os.getpid())
    if found is None or found.process.poll() is not None:
        found = SERVERS[os.getpid()] = ForkServer()
        atexit.register(found.close)
    return found


def text(data: bytes) -> str:
    decoded = data.decode(locale.getpreferredencoding(False))
    return decoded.replace("\r\n", "\n").replace("\r", "\n")


def run_medbot(
    args: Sequence[str | Path],
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    input: str | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    argv = [str(arg) for arg in args]
    with (
        tempfile.TemporaryFile() as stdin,
        tempfile.TemporaryFile() as stdout,
        tempfile.TemporaryFile() as stderr,
    ):
        if input is not None:
            stdin.write(input.encode(locale.getpreferredencoding(False)))
            stdin.seek(0)
        code = server().run(
            argv,
            os.environ if env is None else env,
            Path.cwd() if cwd is None else cwd,
            stdin.fileno(),
            stdout.fileno(),
            stderr.fileno(),
        )
        stdout.seek(0)
        stderr.seek(0)
        done = subprocess.CompletedProcess(
            [sys.executable, "-m", "medbot", *argv], code, text(stdout.read()), text(stderr.read())
        )
    if check:
        done.check_returncode()
    return done
