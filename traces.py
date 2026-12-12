from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter
from pydantic.dataclasses import dataclass

Result = Literal["Applied", "AlreadyApplied"]


@dataclass(frozen=True)
class HistoryRow:
    id: str
    kind: Literal["history_row"]
    tab: Literal["vaccines", "prescriptions", "dental records", "physicals"]
    record_id: str
    result: Result


@dataclass(frozen=True)
class HoldPlaced:
    id: str
    kind: Literal["hold_placed"]
    service: str
    provider: str
    at: str
    result: Result


@dataclass(frozen=True)
class HoldMoved:
    id: str
    kind: Literal["hold_moved"]
    hold_id: str
    service: str
    from_at: str
    to_at: str
    result: Result


@dataclass(frozen=True)
class PortalMessageRead:
    id: str
    kind: Literal["portal_message_read"]
    portal: str
    message_id: str
    result: Result


@dataclass(frozen=True)
class PortalMessageSent:
    id: str
    kind: Literal["portal_message_sent"]
    portal: str
    draft_id: str
    result: Result


Trace = HistoryRow | HoldPlaced | HoldMoved | PortalMessageRead | PortalMessageSent
TRACE = TypeAdapter(Trace)
TRACES = Path("traces.jsonl")
