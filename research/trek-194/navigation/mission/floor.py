"""SDD-181. One active writer, original operation readback only for unresolved effects."""
from typing import Protocol

from edge_contracts.mission_order import digest
from edge_contracts.live_mission import require
from navigation.open_floor.continuation import Session


class Site(Protocol):
    site: str

    def view(self) -> dict: ...
    def edit(self, revision: int) -> str | None: ...
    def execute(self, intent: dict) -> dict | None: ...
    def query(self, operation_id: str) -> dict | None: ...


def run(site: Site, journal, identity, order):
    task = "floor/" + digest(identity["operation_id"])
    session = Session(journal, task, identity["trace_id"], identity["binding"])
    session.request("start", "start", text=order["text"], site=site.site)
    while True:
        state = session.read()
        if state["report"]:
            return dict(report=state["report"])
        if state["pending"]:
            command = state["pending"]
            receipt = site.query(command["operation_id"])
        else:
            revision = state["revision"]
            edit = site.edit(revision)
            if edit is not None:
                require(revision < 64, "edit_limit")
                updated = session.request(f"edit/{revision}", "edit", revision=revision, text=edit)
                require(updated["revision"] > revision, "not_an_edit")
                continue
            require(state["seq"] < 4096, "step_budget")
            command = session.request(f"step/{state['seq']}", "step", view=site.view())
            if "report" in command:
                return command
            receipt = site.execute(command)
        if receipt is None:
            return None
        require(receipt["command"] == command and receipt["status"] == "applied", "unbound_effect")
        session.request("ack/" + command["operation_id"], "ack", witness=receipt)
