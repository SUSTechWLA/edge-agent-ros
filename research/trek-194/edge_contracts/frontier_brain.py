"""Zero-dependency contracts for Cloud Frontier Escalation & Direct Embodied Control (SDD-070).

Layer 0 contract module: strictly Python standard library only.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
import re
from types import MappingProxyType
from typing import Any


ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
DOF_RE = re.compile(r"[a-z][a-z0-9_]{1,47}")

LOCAL_PROVIDERS = ("ollama", "llamacpp")
CLOUD_PROVIDER_PREFIXES: dict[str, tuple[str, ...]] = {
    "deepseek": ("deepseek-",),
    "anthropic": ("claude-",),
    "openai": ("gpt-", "astra-"),
    "gemini": ("gemini-",),
}

ALL_CLOUD_PREFIXES: tuple[str, ...] = tuple(
    prefix for prefixes in CLOUD_PROVIDER_PREFIXES.values() for prefix in prefixes
)

# Hard physical safety latches that NO cloud model may ever override or bypass.
NON_BYPASSABLE_FAULTS: frozenset[str] = frozenset(
    {
        "estop_latched",
        "recovery_required_unsettled",
        "inter_sensor_stamp_skew",
        "stale_sensor_frame",
        "hardware_ack_missing",
        "base_occupied",
        "lease_conflict",
    }
)

# Edge bottlenecks eligible for cloud System-2 diagnosis and bounded self-healing.
ESCALATABLE_FAULTS: frozenset[str] = frozenset(
    {
        "planner.unsupported",
        "mapless_semantic_unknown",
        "corridor_blocked",
        "repeated_local_replan_stall",
        "frontier_exhausted_below_target",
        "steppable_veto",
        "slam_degraded",
        "capability_missing",
        "gnss_off_network",
        "dead_end_loop",
    }
)

REPAIR_KINDS: tuple[str, ...] = (
    "REPLAN_SUBGOALS",
    "ACTIVE_PERCEPTION_SCAN",
    "ADAPT_TRAVERSABILITY",
    "DELEGATE_CAPABILITY_AUTHOR",
    "SAFE_ABORT_WITH_DIAGNOSIS",
)

DIRECT_PRIMITIVES: tuple[str, ...] = (
    "BOUNDED_TWIST_PULSE",
    "BODY_DELTA_POSE",
    "MORPHOLOGY_ACTION",
    "HOLD_AND_FINISH",
)

HARNESS_TOOL_NAMES: tuple[str, ...] = (
    "inspect_ros_graph",
    "capture_multimodal_scene",
    "move_body_delta",
    "pulse_twist",
    "set_morphology_dof",
    "synthesize_and_run_skill",
    "complete_takeover",
    "abort_takeover",
)

EXECUTION_PATHS: tuple[str, ...] = (
    "FRAMEWORK_STRUCTURED_PATH",
    "OPEN_ENDED_TAKEOVER_PATH",
    "EDGE_NATIVE_PATH",
    "FRONTIER_AGENTIC_TAKEOVER_PATH",
    "BLOCKED_BY_SAFETY_LATCH",
)

FREEDOM_TIERS: tuple[str, ...] = (
    "DISABLED",
    "PRIMITIVES_ONLY",
    "SANDBOXED_SCRIPT",
)

# JSON Schema compatible with model_provider/structured.py
REPAIR_PROPOSAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(REPAIR_KINDS)},
        "diagnosis": {"type": "string", "minLength": 1, "maxLength": 600},
        "detour_waypoints_xy": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "array",
                "minItems": 2,
                "maxItems": 2,
                "items": {"type": "number", "minimum": -2000.0, "maximum": 2000.0},
            },
        },
        "fallback_place": {"type": "string", "maxLength": 120},
        "scan_yaw_offsets_deg": {
            "type": "array",
            "maxItems": 3,
            "items": {"type": "number", "minimum": -90.0, "maximum": 90.0},
        },
        "switch_to_rolling_window": {"type": "boolean"},
        "relax_preferred_weight": {"type": "boolean"},
        "capability_spec": {"type": "string", "maxLength": 400},
        "operator_advice": {"type": "string", "maxLength": 400},
    },
    "required": ["kind", "diagnosis"],
    "additionalProperties": False,
}

DIRECT_CONTROL_COMMAND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "primitive": {"type": "string", "enum": list(DIRECT_PRIMITIVES)},
        "reason": {"type": "string", "minLength": 1, "maxLength": 320},
        "linear_x_mps": {"type": "number", "minimum": -0.50, "maximum": 0.60},
        "linear_y_mps": {"type": "number", "minimum": -0.40, "maximum": 0.40},
        "linear_z_mps": {"type": "number", "minimum": -0.40, "maximum": 0.40},
        "angular_z_radps": {"type": "number", "minimum": -1.20, "maximum": 1.20},
        "duration_ms": {"type": "integer", "minimum": 100, "maximum": 1500},
        "dx_m": {"type": "number", "minimum": -0.60, "maximum": 0.60},
        "dy_m": {"type": "number", "minimum": -0.60, "maximum": 0.60},
        "dz_m": {"type": "number", "minimum": -0.50, "maximum": 0.50},
        "dyaw_deg": {"type": "number", "minimum": -60.0, "maximum": 60.0},
        "max_speed_mps": {"type": "number", "minimum": 0.05, "maximum": 0.50},
        "morphology_dof": {"type": "string", "maxLength": 48},
        "morphology_target": {"type": "number", "minimum": -3.1416, "maximum": 3.1416},
    },
    "required": ["primitive", "reason"],
    "additionalProperties": False,
}


def _finite(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def canonical_digest(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def route_matches_provider(alias: str, provider: str) -> bool:
    """Enforce deterministic namespace isolation between local edge and cloud frontier routes."""
    if not isinstance(alias, str) or not isinstance(provider, str):
        return False
    if provider in LOCAL_PROVIDERS:
        return not alias.startswith(ALL_CLOUD_PREFIXES)
    prefixes = CLOUD_PROVIDER_PREFIXES.get(provider)
    if not prefixes:
        return False
    return alias.startswith(prefixes)


def classify_escalation_eligibility(fault_code: str) -> tuple[bool, str]:
    """Determine whether an edge fault can be escalated to a cloud frontier model."""
    if not isinstance(fault_code, str) or not fault_code.strip():
        return False, "invalid_fault_code"
    code = fault_code.strip()
    if code in NON_BYPASSABLE_FAULTS:
        return False, "ESCALATION_FORBIDDEN_SAFETY_LATCH"
    if code in ESCALATABLE_FAULTS:
        return True, "ok"
    return False, "unlisted_fault_not_escalatable"


@dataclass(frozen=True)
class IncidentSnapshot:
    task_id: str
    operation_id: str
    fault_code: str
    goal_text: str
    pose_xy_yaw: tuple[float, float, float]
    locomotion_profile: str
    allow_steppable: bool
    slam_state: str
    min_clearance_m: float | None
    known_places: tuple[str, ...] = ()
    failed_attempts: int = 0
    extra_context: dict[str, Any] = field(default_factory=dict)

    def to_prompt_dict(self) -> dict[str, Any]:
        x, y, yaw = self.pose_xy_yaw
        return {
            "task_id": self.task_id,
            "operation_id": self.operation_id,
            "fault_code": self.fault_code,
            "goal_text": self.goal_text[:500],
            "pose_xy_yaw": [round(float(x), 3), round(float(y), 3), round(float(yaw), 4)],
            "locomotion_profile": self.locomotion_profile,
            "allow_steppable": bool(self.allow_steppable),
            "slam_state": self.slam_state,
            "min_clearance_m": (round(self.min_clearance_m, 3)
                                if type(self.min_clearance_m) in (float, int)
                                and 0 <= self.min_clearance_m < math.inf else None),
            "known_places": list(self.known_places[:32]),
            "failed_attempts": int(self.failed_attempts),
            "extra_context": self.extra_context,
        }


@dataclass(frozen=True)
class RepairProposal:
    kind: str
    diagnosis: str
    detour_waypoints_xy: tuple[tuple[float, float], ...] = ()
    fallback_place: str = ""
    scan_yaw_offsets_deg: tuple[float, ...] = ()
    switch_to_rolling_window: bool = False
    relax_preferred_weight: bool = False
    capability_spec: str = ""
    operator_advice: str = ""


def validate_repair_proposal(
    raw: dict[str, Any],
    *,
    known_places: tuple[str, ...] = (),
    max_detour_radius_m: float = 120.0,
    origin_xy: tuple[float, float] = (0.0, 0.0),
) -> RepairProposal:
    """Validate and normalize a cloud frontier RepairProposal under physical invariants."""
    if not isinstance(raw, dict):
        raise ValueError("repair_proposal_not_object")
    kind = raw.get("kind")
    if kind not in REPAIR_KINDS:
        raise ValueError(f"unsupported_repair_kind:{kind}")
    diagnosis = raw.get("diagnosis")
    if not isinstance(diagnosis, str) or not 1 <= len(diagnosis.strip()) <= 600:
        raise ValueError("invalid_repair_diagnosis")

    detours: list[tuple[float, float]] = []
    for pt in raw.get("detour_waypoints_xy") or []:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2 or not (_finite(pt[0]) and _finite(pt[1])):
            raise ValueError("invalid_detour_waypoint")
        wx, wy = float(pt[0]), float(pt[1])
        if math.hypot(wx - origin_xy[0], wy - origin_xy[1]) > max_detour_radius_m:
            raise ValueError("detour_waypoint_exceeds_horizon")
        detours.append((round(wx, 4), round(wy, 4)))
    if len(detours) > 4:
        raise ValueError("too_many_detour_waypoints")

    fallback_place = str(raw.get("fallback_place") or "").strip()
    if len(fallback_place) > 120:
        raise ValueError("fallback_place_too_long")
    if fallback_place and fallback_place not in known_places:
        raise ValueError("fallback_place_not_in_known_places")

    scans: list[float] = []
    for ang in raw.get("scan_yaw_offsets_deg") or []:
        if not _finite(ang) or not -90.0 <= float(ang) <= 90.0:
            raise ValueError("invalid_scan_yaw_offset")
        scans.append(round(float(ang), 2))
    if len(scans) > 3:
        raise ValueError("too_many_scan_offsets")

    switch_rolling = bool(raw.get("switch_to_rolling_window", False))
    relax_pref = bool(raw.get("relax_preferred_weight", False))
    cap_spec = str(raw.get("capability_spec") or "").strip()
    op_advice = str(raw.get("operator_advice") or "").strip()
    if len(cap_spec) > 400 or len(op_advice) > 400:
        raise ValueError("repair_text_field_too_long")

    # Enforce kind-specific completeness
    if kind == "REPLAN_SUBGOALS" and not detours and not fallback_place:
        raise ValueError("replan_subgoals_requires_detour_or_place")
    if kind == "ACTIVE_PERCEPTION_SCAN" and not scans:
        raise ValueError("active_perception_requires_scan_offsets")
    if kind == "ADAPT_TRAVERSABILITY" and not (switch_rolling or relax_pref):
        raise ValueError("adapt_traversability_requires_flag")
    if kind == "DELEGATE_CAPABILITY_AUTHOR" and not cap_spec:
        raise ValueError("delegate_capability_requires_spec")

    return RepairProposal(
        kind=kind,
        diagnosis=diagnosis.strip(),
        detour_waypoints_xy=tuple(detours),
        fallback_place=fallback_place,
        scan_yaw_offsets_deg=tuple(scans),
        switch_to_rolling_window=switch_rolling,
        relax_preferred_weight=relax_pref,
        capability_spec=cap_spec,
        operator_advice=op_advice,
    )


@dataclass(frozen=True)
class DirectControlCommand:
    primitive: str
    reason: str
    linear_x_mps: float = 0.0
    linear_y_mps: float = 0.0
    linear_z_mps: float = 0.0
    angular_z_radps: float = 0.0
    duration_ms: int = 400
    dx_m: float = 0.0
    dy_m: float = 0.0
    dz_m: float = 0.0
    dyaw_deg: float = 0.0
    max_speed_mps: float = 0.20
    morphology_dof: str = ""
    morphology_target: float = 0.0


def validate_direct_control_command(
    raw: dict[str, Any],
    *,
    max_pulse_displacement_m: float = 0.50,
) -> DirectControlCommand:
    """Validate a single bounded direct-control primitive proposed by a frontier VLM/VLA."""
    if not isinstance(raw, dict):
        raise ValueError("direct_command_not_object")
    primitive = raw.get("primitive")
    if primitive not in DIRECT_PRIMITIVES:
        raise ValueError(f"unsupported_direct_primitive:{primitive}")
    reason = raw.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 320:
        raise ValueError("invalid_direct_reason")

    if primitive == "HOLD_AND_FINISH":
        return DirectControlCommand(primitive=primitive, reason=reason.strip(), duration_ms=100)

    if primitive == "BOUNDED_TWIST_PULSE":
        vx = float(raw.get("linear_x_mps", 0.0))
        vy = float(raw.get("linear_y_mps", 0.0))
        vz = float(raw.get("linear_z_mps", 0.0))
        wz = float(raw.get("angular_z_radps", 0.0))
        dur = raw.get("duration_ms", 400)
        if not all(_finite(v) for v in (vx, vy, vz, wz)) or type(dur) is not int:
            raise ValueError("invalid_twist_pulse_numbers")
        if not 100 <= dur <= 1500:
            raise ValueError("pulse_duration_out_of_bounds")
        speed_mag = math.sqrt(vx * vx + vy * vy + vz * vz)
        if speed_mag * (dur / 1000.0) > max_pulse_displacement_m + 1e-6:
            raise ValueError("pulse_predicted_displacement_exceeds_bound")
        return DirectControlCommand(
            primitive=primitive,
            reason=reason.strip(),
            linear_x_mps=vx,
            linear_y_mps=vy,
            linear_z_mps=vz,
            angular_z_radps=wz,
            duration_ms=dur,
        )

    if primitive == "BODY_DELTA_POSE":
        dx = float(raw.get("dx_m", 0.0))
        dy = float(raw.get("dy_m", 0.0))
        dz = float(raw.get("dz_m", 0.0))
        dyaw = float(raw.get("dyaw_deg", 0.0))
        vmax = float(raw.get("max_speed_mps", 0.20))
        if not all(_finite(v) for v in (dx, dy, dz, dyaw, vmax)):
            raise ValueError("invalid_body_delta_numbers")
        if abs(dx) > 0.60 or abs(dy) > 0.60 or abs(dz) > 0.50 or abs(dyaw) > 60.0:
            raise ValueError("body_delta_exceeds_step_bounds")
        if not 0.05 <= vmax <= 0.50:
            raise ValueError("invalid_max_speed_mps")
        return DirectControlCommand(
            primitive=primitive,
            reason=reason.strip(),
            dx_m=dx,
            dy_m=dy,
            dz_m=dz,
            dyaw_deg=dyaw,
            max_speed_mps=vmax,
        )

    # MORPHOLOGY_ACTION
    dof = str(raw.get("morphology_dof") or "").strip()
    target = raw.get("morphology_target")
    if not DOF_RE.fullmatch(dof) or not _finite(target):
        raise ValueError("invalid_morphology_action")
    return DirectControlCommand(
        primitive=primitive,
        reason=reason.strip(),
        morphology_dof=dof,
        morphology_target=float(target),
    )


# A scalar position cannot stand for a twist, joint vector or gait.
SCALAR_MORPHOLOGY_UNITS = MappingProxyType({"gripper_width": "m", "gripper_angle": "rad", "body_height": "m"})


@dataclass(frozen=True)
class MorphologyWitness:
    """SDD-106. Evidence for a single axis only. No object effect is implied."""
    operation_id: str
    lease_id: str
    embodiment_id: str
    dof: str
    unit: str
    actuator_id: str
    observer_id: str
    target: float
    position: float
    tolerance: float
    accepted_s: float
    quiet_start_s: float
    measured_s: float
    stationary_seconds: float
    sample_count: int


@dataclass(frozen=True)
class DirectControlReceipt:
    operation_id: str
    lease_id: str
    primitive: str
    outcome: str
    ticks_executed: int
    settled_in_safe_hold: bool
    actual_dx_m: float
    actual_dy_m: float
    actual_dyaw_deg: float
    min_clearance_observed_m: float | None
    detail: str = ""
    morphology_witness: MorphologyWitness | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **({"morphology_witness": asdict(self.morphology_witness)} if self.morphology_witness else {}),
            "operation_id": self.operation_id,
            "lease_id": self.lease_id,
            "primitive": self.primitive,
            "outcome": self.outcome,
            "ticks_executed": self.ticks_executed,
            "settled_in_safe_hold": self.settled_in_safe_hold,
            "actual_dx_m": round(self.actual_dx_m, 4),
            "actual_dy_m": round(self.actual_dy_m, 4),
            "actual_dyaw_deg": round(self.actual_dyaw_deg, 3),
            "min_clearance_observed_m": (
                None if self.min_clearance_observed_m is None else round(self.min_clearance_observed_m, 4)
            ),
            "detail": self.detail,
        }


def verified_direct_receipt(receipt: dict[str, Any], primitive: str,
                            command: dict[str, Any] | None = None) -> bool:
    """Check the trusted provider's receipt shape. No reconstruction of missing evidence."""
    if not (isinstance(receipt, dict) and receipt.get("primitive") == primitive
            and primitive in ("BOUNDED_TWIST_PULSE", "BODY_DELTA_POSE", "MORPHOLOGY_ACTION")
            and receipt.get("outcome") == "COMPLETED_AND_SETTLED"
            and receipt.get("settled_in_safe_hold") is True
            and all(isinstance(receipt.get(k), str) and receipt[k].strip() for k in ("operation_id", "lease_id"))):
        return False
    if primitive != "MORPHOLOGY_ACTION":
        return True
    try:
        witness = MorphologyWitness(**receipt["morphology_witness"])
        return bool(
            witness.operation_id == receipt["operation_id"] and witness.lease_id == receipt["lease_id"]
            and all(isinstance(s, str) and s.strip() for s in
                    (witness.embodiment_id, witness.dof, witness.unit, witness.actuator_id, witness.observer_id))
            and SCALAR_MORPHOLOGY_UNITS.get(witness.dof) == witness.unit
            and witness.actuator_id != witness.observer_id
            and all(_finite(v) for v in (witness.target, witness.position, witness.tolerance,
                                         witness.accepted_s, witness.quiet_start_s, witness.measured_s,
                                         witness.stationary_seconds))
            and type(witness.sample_count) is int and witness.sample_count >= 3
            and witness.accepted_s < witness.quiet_start_s
            and .1 <= witness.stationary_seconds <= 10.
            and witness.measured_s - witness.quiet_start_s >= witness.stationary_seconds
            and witness.measured_s <= witness.accepted_s + witness.stationary_seconds + 2.
            and witness.tolerance > 0 and abs(witness.target - witness.position) <= witness.tolerance
            and (command is None or (command.get("morphology_dof") == witness.dof
                                     and command.get("morphology_target") == witness.target))
        )
    except (TypeError, KeyError, OverflowError):
        return False


# Schema for a single turn in the Path-2 Frontier Agentic Takeover Loop (Codex / Astra / Claude style)
TAKEOVER_TURN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": list(HARNESS_TOOL_NAMES)},
        "thought": {"type": "string", "minLength": 1, "maxLength": 600},
        "dx_m": {"type": "number", "minimum": -0.60, "maximum": 0.60},
        "dy_m": {"type": "number", "minimum": -0.60, "maximum": 0.60},
        "dyaw_deg": {"type": "number", "minimum": -60.0, "maximum": 60.0},
        "max_speed_mps": {"type": "number", "minimum": 0.05, "maximum": 0.45},
        "linear_x_mps": {"type": "number", "minimum": -0.40, "maximum": 0.50},
        "linear_y_mps": {"type": "number", "minimum": -0.35, "maximum": 0.35},
        "angular_z_radps": {"type": "number", "minimum": -1.00, "maximum": 1.00},
        "duration_ms": {"type": "integer", "minimum": 100, "maximum": 1500},
        "morphology_dof": {"type": "string", "maxLength": 48},
        "morphology_target": {"type": "number", "minimum": -3.1416, "maximum": 3.1416},
        "skill_name": {"type": "string", "maxLength": 64},
        "skill_code": {"type": "string", "maxLength": 8192},
        "summary": {"type": "string", "maxLength": 600},
    },
    "required": ["tool", "thought"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class TakeoverPolicy:
    """Explicit restrictions governing open-ended frontier model takeover (Path 2)."""

    freedom_tier: str = "SANDBOXED_SCRIPT"
    max_spatial_radius_m: float = 5.0
    max_wall_time_s: float = 60.0
    max_turns: int = 8
    max_consecutive_vetoes: int = 3
    max_motion_calls_per_skill: int = 12
    max_speed_scale: float = 0.30
    require_attended_hardware_ack: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "freedom_tier": self.freedom_tier,
            "max_spatial_radius_m": self.max_spatial_radius_m,
            "max_wall_time_s": self.max_wall_time_s,
            "max_turns": self.max_turns,
            "max_consecutive_vetoes": self.max_consecutive_vetoes,
            "max_motion_calls_per_skill": self.max_motion_calls_per_skill,
            "max_speed_scale": self.max_speed_scale,
            "require_attended_hardware_ack": self.require_attended_hardware_ack,
        }


def validate_takeover_policy(raw: dict[str, Any] | TakeoverPolicy) -> TakeoverPolicy:
    if isinstance(raw, TakeoverPolicy):
        raw = raw.to_dict()
    if not isinstance(raw, dict):
        raise ValueError("invalid_takeover_policy")
    tier = str(raw.get("freedom_tier", "SANDBOXED_SCRIPT"))
    if tier not in FREEDOM_TIERS:
        raise ValueError(f"unsupported_freedom_tier:{tier}")
    radius = float(raw.get("max_spatial_radius_m", 5.0))
    wall_s = float(raw.get("max_wall_time_s", 60.0))
    turns = int(raw.get("max_turns", 8))
    vetoes = int(raw.get("max_consecutive_vetoes", 3))
    mcalls = int(raw.get("max_motion_calls_per_skill", 12))
    scale = float(raw.get("max_speed_scale", 0.30))
    if not (_finite(radius) and 0.5 <= radius <= 30.0):
        raise ValueError("invalid_max_spatial_radius_m")
    if not (_finite(wall_s) and 5.0 <= wall_s <= 300.0):
        raise ValueError("invalid_max_wall_time_s")
    if not 1 <= turns <= 20:
        raise ValueError("invalid_max_turns")
    if not 1 <= vetoes <= 10:
        raise ValueError("invalid_max_consecutive_vetoes")
    if not 1 <= mcalls <= 32:
        raise ValueError("invalid_max_motion_calls_per_skill")
    if not (_finite(scale) and 0.05 <= scale <= 1.0):
        raise ValueError("invalid_max_speed_scale")
    return TakeoverPolicy(
        freedom_tier=tier,
        max_spatial_radius_m=radius,
        max_wall_time_s=wall_s,
        max_turns=turns,
        max_consecutive_vetoes=vetoes,
        max_motion_calls_per_skill=mcalls,
        max_speed_scale=scale,
        require_attended_hardware_ack=bool(raw.get("require_attended_hardware_ack", True)),
    )


@dataclass(frozen=True)
class PathRoutingDecision:
    selected_path: str
    reason_code: str
    detail: str
    escalated_from_framework: bool
    planner_model: str = ""
    freedom_tier: str = "DISABLED"

    @property
    def escalated_from_edge(self) -> bool:
        return self.escalated_from_framework

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_path": self.selected_path,
            "reason_code": self.reason_code,
            "detail": self.detail,
            "escalated_from_framework": self.escalated_from_framework,
            "planner_model": self.planner_model,
            "freedom_tier": self.freedom_tier,
        }
