"""Edge-to-Cloud System-2 Escalation & Bounded Self-Healing Coordinator (SDD-070).

When the fast edge planner or local navigation loop encounters an escalatable
bottleneck while the robot is safely held, this coordinator packages a sanitized
IncidentSnapshot, queries an authorized cloud frontier model (Claude, GPT-Astra,
Gemini, or DeepSeek) via model_provider, validates the returned RepairProposal
against physical invariants, and records causal events in ModuleJournal.

Hard safety latches (E-stop, unsettled stop-witness, sensor clock skew) are
NEVER allowed to escalate or be overridden by any model.
"""
from __future__ import annotations

from contextlib import closing, nullcontext
from dataclasses import dataclass
import json
import os
import sqlite3
from threading import RLock
import time
import uuid
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from edge_contracts.model_advice import correlation_headers
from edge_contracts.model_receipt import ollama_chat_content
from edge_contracts.frontier_brain import (
    REPAIR_PROPOSAL_SCHEMA,
    IncidentSnapshot,
    RepairProposal,
    canonical_digest,
    classify_escalation_eligibility,
    validate_repair_proposal,
)
if __package__:
    from .module_journal import ModuleJournal
else:
    from module_journal import ModuleJournal


SYSTEM_REPAIR_PROMPT = (
    "You are the Cloud Frontier System-2 Diagnostic & Self-Healing Advisor for an embodied ROS 2 robot. "
    "Only propose a plan. No motion authority, stop state or goal identity is implied. "
    "Null clearance is unknown. Never infer a semantic destination from an unverified waypoint. "
    "Analyze the IncidentSnapshot and output ONE bounded JSON RepairProposal matching the schema:\n"
    "- Choose REPLAN_SUBGOALS with up to 4 detour_waypoints_xy (within local clear bounds) or an existing fallback_place from known_places.\n"
    "- Choose ACTIVE_PERCEPTION_SCAN with up to 3 scan_yaw_offsets_deg in [-90, 90] when occluded signs/doors need multi-view observation.\n"
    "- Choose ADAPT_TRAVERSABILITY (switch_to_rolling_window or relax_preferred_weight) when global alignment/prior is stale; NEVER ask a wheeled robot to climb stairs.\n"
    "- Choose DELEGATE_CAPABILITY_AUTHOR with capability_spec when a pure read/software calculation tool is missing.\n"
    "- Choose SAFE_ABORT_WITH_DIAGNOSIS when physical reality makes the goal unsafe or unreachable."
)


@dataclass(frozen=True)
class EscalationOutcome:
    status: str
    fault_code: str
    cloud_model: str
    proposal: RepairProposal | None
    reason: str
    attempt_index: int
    event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "fault_code": self.fault_code,
            "cloud_model": self.cloud_model,
            "reason": self.reason,
            "attempt_index": self.attempt_index,
            "event_id": self.event_id,
            "proposal": None
            if self.proposal is None
            else {
                "kind": self.proposal.kind,
                "diagnosis": self.proposal.diagnosis,
                "detour_waypoints_xy": [list(pt) for pt in self.proposal.detour_waypoints_xy],
                "fallback_place": self.proposal.fallback_place,
                "scan_yaw_offsets_deg": list(self.proposal.scan_yaw_offsets_deg),
                "switch_to_rolling_window": self.proposal.switch_to_rolling_window,
                "relax_preferred_weight": self.proposal.relax_preferred_weight,
                "capability_spec": self.proposal.capability_spec,
                "operator_advice": self.proposal.operator_advice,
            },
        }


VERSION = "1.1.0"


def _default_http_transport(url: str, payload: dict[str, Any], timeout_s: float, *, context=None) -> dict[str, Any]:
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = Request(url.rstrip("/") + "/api/chat", data=raw,
                  headers={"Content-Type": "application/json", **correlation_headers(context or {})})
    with urlopen(req, timeout=timeout_s) as resp:
        body = resp.read(524289)
        if len(body) > 524288:
            raise ValueError("model.response_too_large")
        return json.loads(body.decode("utf-8"))


class CloudEscalationCoordinator:
    """Bounded System-2 self-healing coordinator backed by model_provider."""

    def __init__(
        self,
        *,
        model_url: str | None = None,
        cloud_model: str | None = None,
        journal: ModuleJournal | None = None,
        journal_path=None,
        max_escalations_per_task: int = 2,
        max_detour_radius_m: float = 120.0,
        timeout_s: float = 45.0,
        think: bool = False,
        transport: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    ) -> None:
        if journal is not None and journal_path is not None:
            raise ValueError("ambiguous_cloud_journal")
        if type(max_escalations_per_task) is not int or not 1 <= max_escalations_per_task <= 8:
            raise ValueError("invalid_max_escalations_per_task")
        self.model_url = (model_url if model_url is not None else os.getenv("EDGE_CLOUD_ESCALATION_URL", "")).strip()
        self.cloud_model = (
            cloud_model if cloud_model is not None else os.getenv("EDGE_CLOUD_ESCALATION_MODEL", "claude-sonnet-4-5")
        ).strip()
        self.journal = journal
        self.journal_path = journal_path
        self._lock = RLock()
        self.max_escalations_per_task = max_escalations_per_task
        self.max_detour_radius_m = float(max_detour_radius_m)
        self.timeout_s = float(timeout_s)
        self.think = bool(think)
        self._transport = transport or _default_http_transport
        self._attempt_ids: set[tuple[str, str]] = set()

    def _journal(self):
        if self.journal_path is not None:
            return closing(ModuleJournal(self.journal_path))
        return nullcontext(self.journal)

    def _requests(self, journal, task_id):
        if journal is None:
            return [rid for task, rid in self._attempt_ids if task == task_id]
        # Count legacy events even when they predate explicit request IDs.
        return [row[0] for row in journal.db.execute("""
            SELECT json_extract(event, '$.request_id') FROM module_bus_events
            WHERE json_extract(event, '$.module')='agent.cloud_escalation'
            AND json_extract(event, '$.kind')='escalation.requested'
            AND json_extract(event, '$.task_id')=?""", (task_id,))]

    def task_attempts(self, task_id: str) -> int:
        with self._journal() as journal, (journal.write_lock if journal else self._lock):
            return len(self._requests(journal, task_id))

    def escalate(
        self, snapshot: IncidentSnapshot, *, parent_event_id: str | None = None,
        trace_id: str | None = None, request_id: str | None = None,
    ) -> EscalationOutcome:
        """Reserve once, commit before I/O, never retry an ambiguous exchange here."""
        context = dict(task_id=snapshot.task_id, trace_id=trace_id or snapshot.task_id,
                       operation_id=snapshot.operation_id, request_id=request_id or uuid.uuid4().hex,
                       call_id=uuid.uuid4().hex, parent_event_id=parent_event_id)
        eligible, gate = classify_escalation_eligibility(snapshot.fault_code)
        try:
            correlation_headers(context)
            with self._journal() as journal:
                return self._consult(snapshot, context, journal, eligible, gate)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            # No decision can rely on an unrecordable attempt or result.
            return EscalationOutcome("CLOUD_FALLBACK" if eligible else gate, snapshot.fault_code,
                                     self.cloud_model, None, "Cloud evidence unavailable.", 0)

    def _consult(self, snapshot, context, journal, eligible, gate):
        lock = journal.write_lock if journal else self._lock
        model, url = self.cloud_model, self.model_url

        def emit(stage, code, **fields):
            if journal is None:
                return None
            return journal.emit(dict(
                module="agent.cloud_escalation", kind="escalation." + stage,
                code="escalation." + code, **context,
                level="info" if stage in ("requested", "proposed") else "warn",
                data=dict(fault_code=snapshot.fault_code, cloud_model=model, **fields)))

        def refuse(status, code, reason):
            event = emit("vetoed" if status != "CLOUD_FALLBACK" else "fallback", code,
                         attempts_used=used, cloud_contacted=False)
            return EscalationOutcome(status, snapshot.fault_code, model, None, reason, used, event)

        # A single source may be opened by multiple coordinators. Serialize only
        # the read + append, including across processes. Never commit a caller's work.
        with lock:
            if journal and journal.db.in_transaction:
                raise sqlite3.OperationalError("dedicated journal required")
            with journal.db if journal else nullcontext():
                if journal:
                    journal.db.execute("BEGIN IMMEDIATE")
                ids = self._requests(journal, snapshot.task_id)
                used = len(ids)
                if not eligible:
                    return refuse(gate, gate.lower(), "Safety latch or non-escalatable fault.")
                if context["request_id"] in ids:
                    return refuse("ALREADY_REQUESTED", "already_requested", "Reconcile the original consultation.")
                if used >= self.max_escalations_per_task:
                    return refuse("BUDGET_EXHAUSTED", "budget_exhausted", "Task escalation budget exhausted.")
                if not url:
                    return refuse("CLOUD_FALLBACK", "not_configured", "Cloud escalation is not configured.")
                attempt = used + 1
                prompt_payload = snapshot.to_prompt_dict()
                meta = dict(attempt_index=attempt, snapshot_sha256=canonical_digest(prompt_payload))
                context["attempt_id"] = str(attempt)
                req_event = emit("requested", "requested", **meta)
                if journal is None:
                    self._attempt_ids.add((snapshot.task_id, context["request_id"]))

        context["parent_event_id"] = req_event or context["parent_event_id"]
        chat_body = {
            "model": model, "stream": False, "think": self.think,
            "format": REPAIR_PROPOSAL_SCHEMA,
            "options": {"temperature": 0, "num_predict": 1024},
            "messages": [
                {"role": "system", "content": SYSTEM_REPAIR_PROMPT},
                {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
            ],
        }
        t0 = time.monotonic()
        try:
            if self._transport is _default_http_transport:
                reply = self._transport(url, chat_body, self.timeout_s, context=context)
            else:
                reply = self._transport(url, chat_body, self.timeout_s)
            content = ollama_chat_content(reply, model)
            proposal = validate_repair_proposal(
                json.loads(content), known_places=snapshot.known_places,
                max_detour_radius_m=self.max_detour_radius_m,
                origin_xy=(snapshot.pose_xy_yaw[0], snapshot.pose_xy_yaw[1]),
            )
            if (model, url) != (self.cloud_model, self.model_url):
                raise ValueError("model.route_withdrawn")
        except (HTTPError, URLError, TimeoutError, OSError, KeyError, ValueError, TypeError, RecursionError) as exc:
            proposal = None
            meta["error_type"] = getattr(exc, "code", type(exc).__name__)
        elapsed = time.monotonic() - t0
        meta["elapsed_ms"] = round(elapsed * 1000)
        if elapsed >= self.timeout_s:
            proposal = None
            meta["error_type"] = "model.expired"
        with lock, (journal.db if journal else nullcontext()):
            if proposal is None:
                event = emit("fallback", "cloud_failed", **meta)
                return EscalationOutcome("CLOUD_FALLBACK", snapshot.fault_code, model, None,
                                         "Cloud advice unavailable or invalid.", attempt, event)
            event = emit("proposed", proposal.kind.lower(), repair_kind=proposal.kind, **meta)
            return EscalationOutcome("PROPOSED", snapshot.fault_code, model, proposal,
                                     proposal.diagnosis, attempt, event)
