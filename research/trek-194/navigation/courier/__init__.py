"""Public SDD-182 integration surface for a single, locally managed tool operation."""
from typing import Protocol

from edge_contracts.courier import PROVIDER, VERSION, parse
from navigation.open_floor.journal import Journal

from .policy import Courier, require
from .simulation import SimulatedSite


class Site(Protocol):
    """Implementations own admission, device effects, original receipts and verification."""
    def describe(self) -> dict: ...
    def authorize(self, identity: dict, order: dict) -> None: ...
    def view(self) -> dict: ...
    def edit(self, revision: int) -> str | None: ...
    def execute(self, command: dict) -> dict: ...
    def query(self, operation_id: str) -> dict | None: ...
    def verify(self, report: dict) -> bool: ...


def deliver(text, site: Site, journal: Journal, *, task_id, trace_id, binding, operation_id):
    """Resume on the same identities. A missing original effect must never trigger redispatch."""
    runner = Courier(journal, task_id, trace_id, binding, operation_id)
    state = runner.request("start", "start", text=text, site=site.describe())
    identity = dict(provider=PROVIDER, version=VERSION, task_id=task_id, trace_id=trace_id,
                    binding=binding, parent_operation_id=operation_id)
    site.authorize(identity, parse(text))
    while not state["report"]:
        number = state["frame"]
        if state["pending"]:
            receipt = site.query(state["pending"])
            if receipt is None:
                return dict(delivered=False, reason="awaiting_original_receipt", **state)
        else:
            if state["phase"] == "carry":
                edit = site.edit(state["revision"])
                if edit is not None:
                    state = runner.request(f"edit/{state['revision']}", "edit", text=edit,
                                           revision=state["revision"])
            state = runner.request(f"step/{number}", "step", view=site.view())
            if state["report"]:
                break
            require(state["command"], "concurrent_consumer")
            try:
                receipt = site.execute(state["command"])
            except (TimeoutError, ConnectionError, ValueError):
                return dict(delivered=False, reason="execution_unknown", **runner.read())
        try:
            state = runner.request(f"ack/{number}", "ack", receipt=receipt)
        except ValueError:
            # Reject a mismatched or incomplete effect without retiring its ID.
            return dict(delivered=False, reason="unverified_receipt", **runner.read())

    accepted = site.verify(state["report"]) is True
    return dict(delivered=accepted, reason="verified" if accepted else "independent_check_failed",
                **runner.read())
