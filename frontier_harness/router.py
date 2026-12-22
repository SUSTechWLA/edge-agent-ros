"""Dual-Path Router: Framework-Structured Path (Local OR Cloud LLM) vs Restricted Open-Ended Takeover (SDD-070).

Architectural principle:
  - Cloud frontier models (Claude, GPT-Astra, Gemini, DeepSeek) are a universal
    capability available to BOTH paths via `model_provider`.
  - Path 1 (`EDGE_NATIVE_PATH` / Structured Framework Path) uses registered Tools,
    6-layer ROAM corridors, and C++20 `edge_core` (driven by either local Qwen3 OR
    a cloud frontier planner model). Whenever our structured framework can solve
    the problem, execution stays strictly inside Path 1.
  - Path 2 (`FRONTIER_AGENTIC_TAKEOVER_PATH` / Restricted Open-Ended Takeover) is
    unlocked ONLY when the fixed framework's toolset/corridor pipeline itself
    cannot solve the problem, and is strictly governed by `TakeoverPolicy`
    (FreedomTier, attended hardware ACK, spatial geofence radius, wall-time cap,
    turn cap, and consecutive-veto circuit breaker).
"""
from __future__ import annotations

from typing import Any, Callable

from edge_contracts.frontier_brain import (
    PathRoutingDecision,
    TakeoverPolicy,
    classify_escalation_eligibility,
    validate_takeover_policy,
)


class DualPathTaskRouter:
    """Routes tasks through the structured framework first, unlocking restricted takeover only on framework gaps."""

    def __init__(
        self,
        *,
        takeover_enabled: bool = True,
        policy: TakeoverPolicy | dict[str, Any] | None = None,
        framework_planner_model: str = "qwen3.5:2b",
        environment: str = "simulation",
        hardware_operator_ack: bool = False,
        force_takeover_keywords: tuple[str, ...] = ("深度接管:", "云端接管:", "frontier:", "astra:"),
    ) -> None:
        base_policy = validate_takeover_policy(policy) if policy is not None else TakeoverPolicy()
        if not takeover_enabled:
            base_policy = TakeoverPolicy(
                **{**base_policy.to_dict(), "freedom_tier": "DISABLED"}
            )
        self.policy = base_policy
        self.takeover_enabled = self.policy.freedom_tier != "DISABLED"
        self.framework_planner_model = framework_planner_model.strip()
        self.environment = environment.strip()
        self.hardware_operator_ack = bool(hardware_operator_ack)
        self.force_takeover_keywords = force_takeover_keywords

    def _check_policy_admission(self, trigger_code: str, *, escalated: bool) -> PathRoutingDecision:
        if self.policy.freedom_tier == "DISABLED":
            return PathRoutingDecision(
                selected_path="EDGE_NATIVE_PATH",
                reason_code="takeover_disabled",
                detail=f"Framework reported '{trigger_code}', but Path-2 open-ended takeover is DISABLED by TakeoverPolicy.",
                escalated_from_framework=False,
                planner_model=self.framework_planner_model,
                freedom_tier="DISABLED",
            )
        if self.environment == "hardware" and self.policy.require_attended_hardware_ack and not self.hardware_operator_ack:
            return PathRoutingDecision(
                selected_path="EDGE_NATIVE_PATH",
                reason_code="takeover_requires_attended_ack",
                detail="Hardware open-ended takeover requires explicit attended operator ACK; keeping safe framework hold.",
                escalated_from_framework=False,
                planner_model=self.framework_planner_model,
                freedom_tier=self.policy.freedom_tier,
            )
        return PathRoutingDecision(
            selected_path="FRONTIER_AGENTIC_TAKEOVER_PATH",
            reason_code=trigger_code,
            detail=(
                f"Structured framework could not resolve '{trigger_code}'; unlocking restricted Path-2 takeover "
                f"(tier={self.policy.freedom_tier}, geofence={self.policy.max_spatial_radius_m}m)."
            ),
            escalated_from_framework=escalated,
            planner_model=self.framework_planner_model,
            freedom_tier=self.policy.freedom_tier,
        )

    def decide_initial_path(
        self,
        goal_text: str,
        *,
        edge_can_solve: bool,
        edge_failure_code: str = "",
    ) -> PathRoutingDecision:
        text = (goal_text or "").strip()
        if any(text.lower().startswith(p.lower()) for p in self.force_takeover_keywords):
            return self._check_policy_admission("explicit_operator_takeover", escalated=False)

        if edge_can_solve:
            return PathRoutingDecision(
                selected_path="EDGE_NATIVE_PATH",
                reason_code="framework_capable",
                detail=f"Structured framework (planner_model={self.framework_planner_model}) handles this goal natively.",
                escalated_from_framework=False,
                planner_model=self.framework_planner_model,
                freedom_tier="DISABLED",
            )

        return self.decide_on_edge_failure(edge_failure_code or "planner.unsupported")

    def decide_on_edge_failure(self, fault_code: str) -> PathRoutingDecision:
        eligible, gate = classify_escalation_eligibility(fault_code)
        if not eligible:
            if gate == "ESCALATION_FORBIDDEN_SAFETY_LATCH":
                return PathRoutingDecision(
                    selected_path="BLOCKED_BY_SAFETY_LATCH",
                    reason_code=fault_code,
                    detail="Hard physical safety latch active; neither structured framework nor open-ended takeover may move.",
                    escalated_from_framework=False,
                    planner_model=self.framework_planner_model,
                    freedom_tier="DISABLED",
                )
            return PathRoutingDecision(
                selected_path="EDGE_NATIVE_PATH",
                reason_code=fault_code,
                detail="Fault is not eligible for open-ended takeover; retaining structured framework diagnosis.",
                escalated_from_framework=False,
                planner_model=self.framework_planner_model,
                freedom_tier="DISABLED",
            )

        return self._check_policy_admission(fault_code, escalated=True)

    def execute_dual_path(
        self,
        goal_text: str,
        *,
        run_edge_path: Callable[[str], dict[str, Any]],
        run_frontier_takeover: Callable[[str, dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        """Run Path 1 (structured framework, local or cloud LLM) first; escalate to restricted Path 2 only if unsolved."""
        if any(goal_text.strip().lower().startswith(p.lower()) for p in self.force_takeover_keywords):
            adm = self._check_policy_admission("explicit_operator_takeover", escalated=False)
            if adm.selected_path == "FRONTIER_AGENTIC_TAKEOVER_PATH":
                stripped = goal_text.split(":", 1)[1].strip() if ":" in goal_text else goal_text
                res = run_frontier_takeover(
                    stripped,
                    {"trigger": "explicit_operator_takeover", "policy": self.policy.to_dict()},
                )
                return {
                    "path_used": "FRONTIER_AGENTIC_TAKEOVER_PATH",
                    "routing_decision": adm.to_dict(),
                    "edge_attempt": None,
                    "result": res,
                }

        edge_res = run_edge_path(goal_text)
        if edge_res.get("status") == "SUCCEEDED":
            return {
                "path_used": "EDGE_NATIVE_PATH",
                "planner_model": edge_res.get("planner_model", self.framework_planner_model),
                "edge_attempt": edge_res,
                "result": edge_res,
            }

        fault_code = str(edge_res.get("fault_code") or "planner.unsupported")
        decision = self.decide_on_edge_failure(fault_code)
        if decision.selected_path != "FRONTIER_AGENTIC_TAKEOVER_PATH":
            return {
                "path_used": decision.selected_path,
                "routing_decision": decision.to_dict(),
                "edge_attempt": edge_res,
                "result": edge_res,
            }

        takeover_res = run_frontier_takeover(
            goal_text,
            {**edge_res, "takeover_policy": self.policy.to_dict()},
        )
        return {
            "path_used": "FRONTIER_AGENTIC_TAKEOVER_PATH",
            "routing_decision": decision.to_dict(),
            "edge_attempt": edge_res,
            "result": takeover_res,
        }
