"""SDD-146. Process-local, capability-scoped hints, never action receipts."""
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class WaitKey:
    task_id: str
    trace_id: str
    operation_id: str | None
    parent_event_id: str | None
    request_id: str
    kind: str
    revision: int
    epoch: int
    stage: int
    binding: str
    boot_id: str
    generation: str
    deadline_ns: int
    schema: str = "edge.ready.v1"


@dataclass(frozen=True)
class ReadyPort:
    """The host passes one callback directly to its trusted local producer.

    A serialized key, external payload or self-declared producer is insufficient.
    Sequence starts at one. False means the hint was ignored. No result or
    acknowledgement is transported here.
    """
    key: WaitKey
    _deliver: Callable[[WaitKey, int], bool] = field(repr=False, compare=False)

    def notify(self, sequence: int) -> bool:
        if type(sequence) is not int or not 0 < sequence < 2**63:
            return False
        return self._deliver(self.key, sequence)
