from dataclasses import dataclass
from pathlib import Path

from medbot import sandbox
from medbot.sources import AttachmentRef


@dataclass(frozen=True)
class AttachmentText:
    name: str
    text: str | None
    found: bool = True


def locate(home_root: Path, relative: str) -> Path | None:
    if Path(relative).is_absolute():
        return None
    home = home_root.resolve()
    secrets = home / "secrets"
    for root in (home / "mail", home):
        path = (root / relative).resolve()
        if path.is_relative_to(home) and not path.is_relative_to(secrets) and path.is_file():
            return path
    return None


def read(home_root: Path, attachment: AttachmentRef, log: Path | None) -> AttachmentText:
    path = locate(home_root, attachment.path)
    if path is None:
        return AttachmentText(attachment.name, None, found=False)
    job = sandbox.Job(kind="attachment", name=attachment.name, payload=path.read_bytes())
    result = sandbox.open_untrusted(job, log)
    text = result.get("text")
    if result.get("ok") is True and isinstance(text, str) and text.strip():
        return AttachmentText(attachment.name, text)
    return AttachmentText(attachment.name, None)
