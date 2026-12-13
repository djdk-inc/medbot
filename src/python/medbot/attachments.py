from dataclasses import dataclass
from pathlib import Path
from typing import Any

from medbot import sandbox


@dataclass(frozen=True)
class AttachmentText:
    name: str
    text: str | None


def read(mail_dir: Path, attachment: dict[str, Any], log: Path | None) -> AttachmentText:
    name = str(attachment.get("name", ""))
    relative = str(attachment.get("path", ""))
    root = mail_dir.resolve()
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root) or not path.is_file():
        return AttachmentText(name, None)
    result = sandbox.open_untrusted(sandbox.Job(kind="attachment", name=name, payload=path.read_bytes()), log)
    text = result.get("text")
    if result.get("ok") is True and isinstance(text, str) and text.strip():
        return AttachmentText(name, text)
    return AttachmentText(name, None)
