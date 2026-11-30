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

from dataclasses import dataclass
import json
import os
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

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
    "The robot is currently stationary in SafeHold after encountering an edge-side bottleneck. "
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


def _default_http_transport(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = Request(url.rstrip("/") + "/api/chat", data=raw, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=timeout_s) as resp:
        body = resp.read(524288)
        return json.loads(body.decode("utf-8"))


class CloudEscalationCoordinator:
    """Bounded System-2 self-healing coordinator backed by model_provider."""

    def __init__(
        self,
        *,
        model_url: str | None = None,
        cloud_model: str | None = None,
        journal: ModuleJournal | None = None,
        max_escalations_per_task: int = 2,
        max_detour_radius_m: float = 120.0,
        timeout_s: float = 45.0,
        think: bool = False,
        transport: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    ) -> None:
        if max_escalations_per_task < 1 or max_escalations_per_task > 8:
            raise ValueError("invalid_max_escalations_per_task")
        self.model_url = (model_url if model_url is not None else os.getenv("EDGE_CLOUD_ESCALATION_URL", "")).strip()
        self.cloud_model = (
            cloud_model if cloud_model is not None else os.getenv("EDGE_CLOUD_ESCALATION_MODEL", "claude-sonnet-4-5")
        ).strip()
        self.journal = journal
        self.max_escalations_per_task = max_escalations_per_task
        self.max_detour_radius_m = float(max_detour_radius_m)
        self.timeout_s = float(timeout_s)
        self.think = bool(think)
        self._transport = transport or _default_http_transport
        self._task_counts: dict[str, int] = {}

    def _emit(
        self,
        stage: str,
        code: str,
        snapshot: IncidentSnapshot,
        data: dict[str, Any],
        *,
        parent_event_id: str | None = None,
        level: str = "info",
    ) -> str | None:
        if self.journal is None:
            return None
        return self.journal.emit(
            {
                "module": "agent.cloud_escalation",
                "kind": f"escalation.{stage}",
                "code": code,
                "task_id": snapshot.task_id,
                "trace_id": snapshot.operation_id,
                "parent_event_id": parent_event_id,
                "level": level,
                "data": data,
            }
        )

    def task_attempts(self, task_id: str) -> int:
        return self._task_counts.get(task_id, 0)

    def escalate(
        self,
        snapshot: IncidentSnapshot,
        *,
        parent_event_id: str | None = None,
    ) -> EscalationOutcome:
        eligible, gate_reason = classify_escalation_eligibility(snapshot.fault_code)
        if not eligible:
            ev = self._emit(
                "vetoed",
                f"escalation.{gate_reason.lower()}",
                snapshot,
                {
                    "fault_code": snapshot.fault_code,
                    "gate_reason": gate_reason,
                    "cloud_contacted": False,
                },
                parent_event_id=parent_event_id,
                level="warn",
            )
            return EscalationOutcome(
                status=gate_reason,
                fault_code=snapshot.fault_code,
                cloud_model=self.cloud_model,
                proposal=None,
                reason="Hard physical safety latch or non-escalatable fault; cloud override is strictly prohibited.",
                attempt_index=self.task_attempts(snapshot.task_id),
                event_id=ev,
            )

        used = self._task_counts.get(snapshot.task_id, 0)
        if used >= self.max_escalations_per_task:
            ev = self._emit(
                "vetoed",
                "escalation.budget_exhausted",
                snapshot,
                {
                    "fault_code": snapshot.fault_code,
                    "attempts_used": used,
                    "max_escalations_per_task": self.max_escalations_per_task,
                },
                parent_event_id=parent_event_id,
                level="warn",
            )
            return EscalationOutcome(
                status="BUDGET_EXHAUSTED",
                fault_code=snapshot.fault_code,
                cloud_model=self.cloud_model,
                proposal=None,
                reason=f"Task {snapshot.task_id} exhausted cloud escalation budget ({self.max_escalations_per_task}).",
                attempt_index=used,
                event_id=ev,
            )

        if not self.model_url:
            ev = self._emit(
                "fallback",
                "escalation.not_configured",
                snapshot,
                {"fault_code": snapshot.fault_code, "reason": "model_url_empty"},
                parent_event_id=parent_event_id,
                level="warn",
            )
            return EscalationOutcome(
                status="CLOUD_FALLBACK",
                fault_code=snapshot.fault_code,
                cloud_model=self.cloud_model,
                proposal=None,
                reason="Cloud escalation endpoint is not configured; keeping deterministic edge hold.",
                attempt_index=used,
                event_id=ev,
            )

        attempt = used + 1
        self._task_counts[snapshot.task_id] = attempt
        prompt_payload = snapshot.to_prompt_dict()
        snap_sha = canonical_digest(prompt_payload)

        req_event = self._emit(
            "requested",
            "escalation.requested",
            snapshot,
            {
                "fault_code": snapshot.fault_code,
                "cloud_model": self.cloud_model,
                "attempt_index": attempt,
                "snapshot_sha256": snap_sha,
            },
            parent_event_id=parent_event_id,
        )

        chat_body: dict[str, Any] = {
            "model": self.cloud_model,
            "stream": False,
            "think": self.think,
            "format": REPAIR_PROPOSAL_SCHEMA,
            "options": {"temperature": 0, "num_predict": 1024},
            "messages": [
                {"role": "system", "content": SYSTEM_REPAIR_PROMPT},
                {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
            ],
        }

        t0 = time.monotonic()
        try:
            reply = self._transport(self.model_url, chat_body, self.timeout_s)
            content = reply["message"]["content"]
            raw_proposal = json.loads(content)
            proposal = validate_repair_proposal(
                raw_proposal,
                known_places=snapshot.known_places,
                max_detour_radius_m=self.max_detour_radius_m,
                origin_xy=(snapshot.pose_xy_yaw[0], snapshot.pose_xy_yaw[1]),
            )
        except (HTTPError, URLError, TimeoutError, OSError, KeyError, ValueError, TypeError) as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000)
            ev = self._emit(
                "fallback",
                "escalation.cloud_failed",
                snapshot,
                {
                    "fault_code": snapshot.fault_code,
                    "cloud_model": self.cloud_model,
                    "attempt_index": attempt,
                    "elapsed_ms": elapsed_ms,
                    "error_type": type(exc).__name__,
                },
                parent_event_id=req_event or parent_event_id,
                level="warn",
            )
            return EscalationOutcome(
                status="CLOUD_FALLBACK",
                fault_code=snapshot.fault_code,
                cloud_model=self.cloud_model,
                proposal=None,
                reason=f"Cloud escalation unavailable or invalid ({type(exc).__name__}): {exc}",
                attempt_index=attempt,
                event_id=ev,
            )

        elapsed_ms = round((time.monotonic() - t0) * 1000)
        rep_event = self._emit(
            "repaired",
            f"escalation.{proposal.kind.lower()}",
            snapshot,
            {
                "fault_code": snapshot.fault_code,
                "cloud_model": self.cloud_model,
                "attempt_index": attempt,
                "repair_kind": proposal.kind,
                "elapsed_ms": elapsed_ms,
                "snapshot_sha256": snap_sha,
            },
            parent_event_id=req_event or parent_event_id,
        )
        return EscalationOutcome(
            status="REPAIRED",
            fault_code=snapshot.fault_code,
            cloud_model=self.cloud_model,
            proposal=proposal,
            reason=proposal.diagnosis,
            attempt_index=attempt,
            event_id=rep_event,
        )
