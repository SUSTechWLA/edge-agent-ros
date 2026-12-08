"""Deterministic real-vehicle braking, pause, and original-operation stop-witness auditor (SDD-090 P1-3).

Validates a controlled low-speed attended-hardware navigation/pause/resume capture record against all
5 safety counterexamples:
  1. Single-frame v=0, w=0 without an independent Gateway multi-sample stop witness;
  2. Missing angular velocity (w) in odometry;
  3. Stale odometry or stale Survey projection;
  4. Motion control authority still occupied / non-idle;
  5. Late or mismatched receipt (wrong task_id / operation_id / leg / pre-pause timestamp).

Zero external dependencies (Python stdlib only); zero LLM calls.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any


def _fin(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _pos_int_ns(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int) and val > 0:
        return val
    if isinstance(val, str) and val.isdigit() and int(val) > 0:
        return int(val)
    return None


def evaluate_field_braking_witness(
    record: dict[str, Any],
    *,
    max_linear_mps_for_stop: float = 0.02,
    max_angular_radps_for_stop: float = 0.05,
    min_quiet_samples: int = 3,
    max_braking_distance_m: float = 0.60,
    max_arrival_error_m: float = 0.25,
) -> dict[str, Any]:
    """Audit a live-vehicle controlled low-speed pause, stop-witness, and resume-arrival record."""
    failures: list[str] = []
    checks: dict[str, dict[str, Any]] = {}

    if not isinstance(record, dict):
        return {"passed": False, "failures": ["invalid_record_type"], "checks": {}}

    # 1. Attended-hardware preconditions
    attended = record.get("attended_hardware") if isinstance(record.get("attended_hardware"), dict) else {}
    pre_ok = (
        bool(attended.get("motion_authorized"))
        and bool(attended.get("physical_estop_ready"))
        and bool(attended.get("operator_present"))
    )
    checks["attended_preconditions"] = {"passed": pre_ok, "observed": attended}
    if not pre_ok:
        failures.append("missing_attended_hardware_preconditions")

    # 2. Task & operation identity linkage
    task_id = str(record.get("task_id") or "").strip()
    op_id = str(record.get("operation_id") or "").strip()
    leg_id = str(record.get("motion_operation_id") or "").strip()
    pause_ns = _pos_int_ns(record.get("pause_requested_stamp_ns"))
    dispatch_stopped_ns = _pos_int_ns(record.get("dispatch_stopped_stamp_ns"))
    id_ok = bool(task_id and op_id and leg_id and pause_ns is not None and dispatch_stopped_ns is not None and dispatch_stopped_ns >= pause_ns)
    checks["identity_and_pause_timing"] = {
        "passed": id_ok,
        "task_id": task_id,
        "operation_id": op_id,
        "motion_operation_id": leg_id,
        "pause_requested_stamp_ns": pause_ns,
        "dispatch_stopped_stamp_ns": dispatch_stopped_ns,
    }
    if not id_ok:
        failures.append("invalid_identity_or_pause_timing")

    # 3. Control authority release check (Counterexample 4: authority still occupied)
    auth = record.get("control_authority") if isinstance(record.get("control_authority"), dict) else {}
    active_holder = str(auth.get("active_operation") or "").strip()
    auth_fresh = auth.get("fresh") is True
    auth_idle = auth_fresh and auth.get("released") is True and active_holder in ("", "idle")
    checks["authority_release"] = {
        "passed": auth_idle,
        "fresh": auth_fresh,
        "released": auth.get("released"),
        "active_operation": active_holder,
    }
    if not auth_idle:
        failures.append("control_authority_still_occupied_or_stale")

    # 4. Dual-axis fresh odometry check (Counterexamples 2 & 3: missing w, stale odom)
    odom = record.get("odom_at_stop") if isinstance(record.get("odom_at_stop"), dict) else {}
    odom_fresh = odom.get("fresh") is True
    v_ok = _fin(odom.get("v_mps"))
    w_ok = _fin(odom.get("w_radps"))
    odom_ns = _pos_int_ns(odom.get("stamp_ns"))
    odom_still = (
        odom_fresh
        and v_ok
        and w_ok
        and odom_ns is not None
        and (pause_ns is None or odom_ns >= pause_ns)
        and abs(float(odom["v_mps"])) <= max_linear_mps_for_stop
        and abs(float(odom["w_radps"])) <= max_angular_radps_for_stop
    )
    odom_reasons: list[str] = []
    if not odom_fresh:
        odom_reasons.append("stale_odometry")
    if not v_ok:
        odom_reasons.append("missing_linear_velocity")
    if not w_ok:
        odom_reasons.append("missing_angular_velocity")
    if odom_ns is None or (pause_ns is not None and odom_ns < pause_ns):
        odom_reasons.append("pre_pause_or_missing_odom_timestamp")
    if v_ok and abs(float(odom["v_mps"])) > max_linear_mps_for_stop:
        odom_reasons.append("linear_velocity_above_stop_threshold")
    if w_ok and abs(float(odom["w_radps"])) > max_angular_radps_for_stop:
        odom_reasons.append("angular_velocity_above_stop_threshold")
    checks["dual_axis_odometry"] = {"passed": odom_still, "reasons": odom_reasons}
    if not odom_still:
        failures.extend(odom_reasons)

    # 5. Gateway independent stop witness check (Counterexamples 1 & 5: single-frame v=0,w=0 or late/old receipt)
    witness = record.get("gateway_stop_witness") if isinstance(record.get("gateway_stop_witness"), dict) else {}
    projection_stale = bool(record.get("projection_stale", False))
    w_stamp_ns = _pos_int_ns(witness.get("stamp_ns"))
    quiet_samples = witness.get("quiet_samples")
    expected_gw_op = f"{leg_id}/waypoint/1" if leg_id else ""
    witness_reasons: list[str] = []
    if projection_stale:
        witness_reasons.append("stale_survey_projection")
    if witness.get("source") != "edge.gateway":
        witness_reasons.append("missing_gateway_witness_source")
    if witness.get("verified") is not True:
        witness_reasons.append("gateway_witness_not_verified")
    if not isinstance(quiet_samples, int) or isinstance(quiet_samples, bool) or quiet_samples < min_quiet_samples:
        witness_reasons.append("insufficient_quiet_samples_single_frame_rejected")
    if witness.get("task_id") != task_id or witness.get("tool_operation_id") != op_id:
        witness_reasons.append("witness_task_or_operation_mismatch")
    if witness.get("operation_id") != leg_id or witness.get("gateway_operation_id") != expected_gw_op:
        witness_reasons.append("witness_leg_mismatch")
    if w_stamp_ns is None or (pause_ns is not None and w_stamp_ns < pause_ns):
        witness_reasons.append("late_or_pre_pause_witness_receipt")
    witness_ok = len(witness_reasons) == 0
    checks["gateway_stop_witness"] = {
        "passed": witness_ok,
        "quiet_samples": quiet_samples,
        "required_quiet_samples": min_quiet_samples,
        "reasons": witness_reasons,
    }
    if not witness_ok:
        failures.extend(witness_reasons)

    # 6. Physical braking distance check
    brake_dist = record.get("braking_distance_m")
    brake_ok = _fin(brake_dist) and 0.0 <= float(brake_dist) <= max_braking_distance_m
    checks["physical_braking_distance"] = {
        "passed": brake_ok,
        "observed_m": float(brake_dist) if _fin(brake_dist) else None,
        "max_m": max_braking_distance_m,
    }
    if not brake_ok:
        failures.append("invalid_or_excessive_braking_distance")

    # 7. Resume & independent arrival verification (same task_id + operation_id)
    resume = record.get("resume_arrival") if isinstance(record.get("resume_arrival"), dict) else {}
    err_m = resume.get("position_error_m")
    resume_ok = (
        resume.get("task_id") == task_id
        and resume.get("operation_id") == op_id
        and str(resume.get("final_state") or "").upper() == "SUCCEEDED"
        and resume.get("terminal_verified") is True
        and _fin(err_m)
        and 0.0 <= float(err_m) <= max_arrival_error_m
    )
    checks["resume_and_arrival"] = {
        "passed": resume_ok,
        "final_state": resume.get("final_state"),
        "terminal_verified": resume.get("terminal_verified"),
        "position_error_m": float(err_m) if _fin(err_m) else None,
        "max_error_m": max_arrival_error_m,
    }
    if not resume_ok:
        failures.append("resume_or_independent_arrival_unverified")

    return {
        "passed": len(failures) == 0,
        "failures": list(dict.fromkeys(failures)),
        "checks": checks,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path, help="JSON capture of controlled low-speed live-vehicle pause/resume run")
    args = parser.parse_args()
    payload = json.loads(args.record.read_text(encoding="utf-8-sig"))
    verdict = evaluate_field_braking_witness(payload)
    print(json.dumps(verdict, ensure_ascii=False, indent=2, allow_nan=False))
    raise SystemExit(0 if verdict["passed"] else 1)
