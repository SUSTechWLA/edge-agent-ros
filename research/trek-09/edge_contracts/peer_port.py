"""SDD-108. Read-only local view of peer facts, with no transport or membership policy.

No network access, background work or deployment defaults. Only an independently
authorized provider may populate the view. A fact never grants a shared resource.
"""
from dataclasses import dataclass
from typing import Protocol

from .events import identifier


SERVICE = "peer.observe"
SCHEMA_REF = "contract/peer.observe@1"


def _identifier(value, field):
    if type(value) is not str:
        raise ValueError(f"invalid {field}")
    identifier(value, field)


def _ordinal(value, field, *, minimum=0):
    if type(value) is not int or not minimum <= value < 2**63:
        raise ValueError(f"invalid {field}")


@dataclass(frozen=True, slots=True)
class PeerScope:
    team_id: str
    team_epoch: int
    local_edge_id: str
    frame: str
    map_rev: str

    def __post_init__(self):
        _ordinal(self.team_epoch, "team_epoch")
        for key in ("team_id", "local_edge_id", "frame", "map_rev"):
            _identifier(getattr(self, key), key)


@dataclass(frozen=True, slots=True)
class PeerDelta:
    """Small, immutable status projection. Time and uncertainty are milliseconds.

    References use the originating Edge's namespace. No arbitrary payload,
    address, command, model history or raw sensor data belongs on this port.
    """
    team_id: str
    team_epoch: int
    peer_id: str
    boot_id: str
    source_seq: int
    capture_utc_ms: int
    clock_error_ms: int
    ttl_ms: int
    frame: str
    map_rev: str
    fact: str
    evidence_ref: str
    event_id: str
    trace_id: str
    task_id: str | None = None
    operation_id: str | None = None
    request_id: str | None = None
    parent_event_id: str | None = None

    def __post_init__(self):
        for key in ("team_id", "peer_id", "boot_id", "frame", "map_rev",
                    "evidence_ref", "event_id", "trace_id"):
            _identifier(getattr(self, key), key)
        for key in ("task_id", "operation_id", "request_id", "parent_event_id"):
            value = getattr(self, key)
            if value is not None:
                _identifier(value, key)
        for key in ("team_epoch", "source_seq", "capture_utc_ms", "clock_error_ms"):
            _ordinal(getattr(self, key), key)
        _ordinal(self.ttl_ms, "ttl_ms", minimum=1)
        if self.parent_event_id == self.event_id or self.clock_error_ms >= self.ttl_ms:
            raise ValueError("invalid peer evidence or time window")
        if type(self.fact) is not str or self.fact not in ("ready", "busy", "degraded", "unknown"):
            raise ValueError("unsupported peer status")

    @property
    def source_key(self) -> tuple[str, int, str, str, int]:
        return self.team_id, self.team_epoch, self.peer_id, self.boot_id, self.source_seq


class PeerPort(Protocol):
    def observe_peers(self, scope: PeerScope, freshness: int) -> tuple[PeerDelta, ...]:
        """Read a local snapshot only. Freshness is a maximum age in milliseconds.

        A future provider must check membership, source epoch, clock error, TTL,
        scope and permissions before exposing any value. Never wait for a peer.
        """
        ...


class EmptyPeerPort:
    """Standalone default. Empty means no current observations, never permission."""
    __slots__ = ()

    def observe_peers(self, scope: PeerScope, freshness: int) -> tuple[PeerDelta, ...]:
        if type(scope) is not PeerScope:
            raise ValueError("peer scope required")
        _ordinal(freshness, "freshness", minimum=1)
        return ()
