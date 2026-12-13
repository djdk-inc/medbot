import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Protocol

import typer

from medbot import ledger, readonly
from medbot.effects import emit
from medbot.home import MedbotError, resolve_home
from medbot.oracles import approved_draft, package_problem

Claim = dict[str, Any]


class Backend(Protocol):
    def file(self, adapter: str, claim: Claim) -> str: ...


@dataclass(frozen=True)
class RecordedBackend:
    folder: Path

    def file(self, adapter: str, claim: Claim) -> str:
        confirmation = "REC-" + ledger.digest({"adapter": adapter, "claim": claim})[:12].upper()
        target = self.folder / adapter / f"{claim['draft_id']}.json"
        if readonly.allow("recorded_submission", str(target)):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({**claim, "confirmation": confirmation}, indent=2) + "\n", encoding="utf-8")
        return confirmation


class LiveBackend:
    def file(self, adapter: str, claim: Claim) -> str:
        payer = str(claim["payer"])
        raise MedbotError(f"NEEDS DAVID: {payer} login: submitting to {payer} is the user's step")


class FsaAdministratorAdapter:
    name = "fsa_administrator"

    def submit(self, claim: Claim, backend: Backend) -> str:
        return backend.file(self.name, claim)


class InsurerAdapter:
    name = "insurer"

    def submit(self, claim: Claim, backend: Backend) -> str:
        return backend.file(self.name, claim)


ADAPTERS: dict[str, FsaAdministratorAdapter | InsurerAdapter] = {
    "fsa": FsaAdministratorAdapter(),
    "insurance": InsurerAdapter(),
}


def register(app: typer.Typer) -> None:
    @app.command()
    def submit(
        draft_id: str,
        recorded: Annotated[Path | None, typer.Option("--recorded", help="Record to this folder.")] = None,
    ) -> None:
        home = resolve_home()
        rows = ledger.read(home.ledger)
        mine = [row for row in rows if row.get("draft_id") == draft_id]
        filed = next((row for row in mine if row.get("event") == "filed"), None)
        if filed is not None:
            done = {"filed": draft_id, "adapter": filed["adapter"], "confirmation": filed["confirmation"]}
            emit({**done, "already_filed": True})
            return
        events = {str(row.get("event")) for row in mine}
        path = home.outbox / draft_id / "claim.json"
        state = ledger.draft_status(rows).get(draft_id, {})
        declined = [charge for charge in ledger.charge_ids(state) if charge in ledger.declined_charges(rows)]
        if declined:
            raise MedbotError(f"{draft_id} was rejected: you declined charge {declined[0]}; nothing was filed")
        if not {"approved", "packaged"} <= events or state.get("event") != "packaged":
            raise MedbotError(f"{draft_id} is not packaged; approve it and run medbot run first")
        approved = next(
            (row for row in mine if row.get("event") == "approved" and row.get("draft_hash") == state["draft_hash"]),
            None,
        )
        problem = package_problem(path.parent, approved_draft(home, approved, state))
        if problem is not None:
            raise MedbotError(f"{draft_id} changed since approval ({problem}); nothing was filed")
        claim: Claim = json.loads(path.read_text(encoding="utf-8"))
        adapter = ADAPTERS.get(str(claim.get("claim_kind", "fsa")))
        if adapter is None:
            raise MedbotError(f"no payer adapter for claim kind {claim.get('claim_kind')}")
        backend: Backend = RecordedBackend(recorded) if recorded is not None else LiveBackend()
        confirmation = adapter.submit(claim, backend)
        head = {"draft_id": draft_id, "draft_hash": state["draft_hash"], "charge_ids": state["charge_ids"]}
        row = {"event": "filed", "claim_kind": claim.get("claim_kind", "fsa"), "adapter": adapter.name}
        ledger.append(home.ledger, [{**head, **row, "confirmation": confirmation}])
        emit({"filed": draft_id, "adapter": adapter.name, "confirmation": confirmation})
