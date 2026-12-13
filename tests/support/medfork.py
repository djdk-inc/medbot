import atexit
import gc
import importlib.metadata
import json
import os
import runpy
import socket
import struct
import sys
import tempfile
import threading
from typing import Any, NoReturn

import medbot.cli
import pydantic.plugin._loader
import pydantic.type_adapter
import typer._adapters

PRELOADED = (medbot.cli, pydantic.plugin._loader, pydantic.type_adapter, typer._adapters, importlib.metadata)
HEADER = struct.Struct("!I")
STATUS = struct.Struct("!i")


def exactly(channel: socket.socket, size: int, start: bytes = b"") -> bytes:
    data = start
    while len(data) < size:
        chunk = channel.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


def become(request: dict[str, Any], fds: list[int]) -> NoReturn:
    for target, fd in enumerate(fds):
        os.dup2(fd, target)
        os.close(fd)
    os.chdir(str(request["cwd"]))
    os.environ.clear()
    os.environ.update({str(key): str(value) for key, value in dict(request["env"]).items()})
    tempfile.tempdir = None
    sys.path[0] = os.getcwd()
    sys.argv = ["medbot", *(str(arg) for arg in request["args"])]
    try:
        runpy.run_module("medbot", run_name="__main__", alter_sys=True)
    except SystemExit as stop:
        leave(status_of(stop.code))
    leave(0)


def status_of(code: object) -> int:
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    sys.stderr.write(f"{code}\n")
    return 1


def leave(code: int) -> NoReturn:
    for thread in threading.enumerate():
        if thread is not threading.main_thread() and not thread.daemon:
            thread.join()
    vars(atexit)["_run_exitfuncs"]()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def serve(channel: socket.socket) -> None:
    while True:
        start, fds, _, _ = socket.recv_fds(channel, HEADER.size, 3)
        if not start:
            return
        (size,) = HEADER.unpack(exactly(channel, HEADER.size, start))
        request = json.loads(exactly(channel, size))
        sys.stdout.flush()
        sys.stderr.flush()
        pid = os.fork()
        if pid == 0:
            channel.close()
            become(request, fds)
        for fd in fds:
            os.close(fd)
        _, status = os.waitpid(pid, 0)
        channel.sendall(STATUS.pack(os.waitstatus_to_exitcode(status)))


if __name__ == "__main__":
    gc.collect()
    gc.freeze()
    serve(socket.socket(fileno=int(sys.argv[1])))
