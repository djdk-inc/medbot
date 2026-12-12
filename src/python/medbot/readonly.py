import os

ENV = "MEDBOT_READ_ONLY"
PLANNED: list[dict[str, str]] = []


def active() -> bool:
    return os.environ.get(ENV) == "1"


def allow(kind: str, target: str) -> bool:
    if not active():
        return True
    PLANNED.append({"would": kind, "target": target})
    return False


def planned() -> list[dict[str, str]]:
    return list(PLANNED)
