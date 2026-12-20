"""SDD-101: Pure standard-library contract for cross-energy-cycle patrol work-order continuation.

Defines `edge.patrol_work_order.v1` durable state structures, canonical integrity digests,
deterministic energy/bay admission, physical contact + current charge confirmation witnessing,
map-revision rebinding checks, and independent 3-stream completion auditing.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math

SCHEMA = "edge.patrol_work_order.v1"

VALID_STATES = frozenset({
    "PENDING",
    "RUNNING",
    "DIVERTING_TO_CHARGE",
    "CHARGING",
    "UNDOCKING",
    "REBINDING_MAP",
    "RECOVERY_REQUIRED",
    "HUMAN_INTERVENTION_REQUIRED",
    "SUCCEEDED",
})


class PatrolWorkOrderError(ValueError):
    """Raised when a patrol work-order record violates schema or integrity invariants."""


def canonical_digest(payload) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def station_operation_id(work_order_id: str, station_id: str) -> str:
    return f"{work_order_id}/leg/{station_id}"


def charge_operation_id(work_order_id: str, cycle_index: int, phase: str, bay_id: str) -> str:
    return f"{work_order_id}/charge/{int(cycle_index)}/{phase}/{bay_id}"


def charge_station_anchor(work_order: dict, cursor: int) -> dict:
    stations = work_order["stations"]
    if type(cursor) is not int or not 0 <= cursor < len(stations):
        raise PatrolWorkOrderError("invalid_charge_station_cursor")
    wid = work_order["work_order_id"]
    return {
        "cursor_index": cursor,
        "previous_leg_operation_id": station_operation_id(wid, stations[cursor - 1]["station_id"]) if cursor else None,
        "next_leg_operation_id": station_operation_id(wid, stations[cursor]["station_id"]),
    }


def compute_ledger_digest(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "ledger_digest"}
    return canonical_digest(body)


def seal_work_order(record: dict) -> dict:
    out = copy.deepcopy(record)
    out["ledger_digest"] = compute_ledger_digest(out)
    return out


def verify_work_order_integrity(record: dict) -> None:
    if not isinstance(record, dict) or record.get("schema") != SCHEMA:
        raise PatrolWorkOrderError("invalid_work_order_schema")
    if record.get("state") not in VALID_STATES:
        raise PatrolWorkOrderError(f"invalid_work_order_state:{record.get('state')!r}")
    expected = record.get("ledger_digest")
    if not isinstance(expected, str) or len(expected) != 64:
        raise PatrolWorkOrderError("missing_ledger_digest")
    actual = compute_ledger_digest(record)
    if actual != expected:
        raise PatrolWorkOrderError("ledger_digest_mismatch")
    stations = record.get("stations")
    completed = record.get("completed_stations")
    cursor = record.get("cursor_index")
    if not isinstance(stations, list) or not stations:
        raise PatrolWorkOrderError("empty_work_order_stations")
    if not isinstance(completed, list) or type(cursor) is not int or not 0 <= cursor <= len(stations):
        raise PatrolWorkOrderError("invalid_work_order_cursor")
    station_ids = [s["station_id"] for s in stations]
    completed_ids = [c["station_id"] for c in completed]
    if len(set(station_ids)) != len(station_ids):
        raise PatrolWorkOrderError("duplicate_station_ids")
    if len(set(completed_ids)) != len(completed_ids):
        raise PatrolWorkOrderError("duplicate_completed_station")
    if completed_ids != station_ids[:cursor]:
        raise PatrolWorkOrderError("completed_stations_cursor_mismatch")
    if record.get("state") == "SUCCEEDED" and record.get("pending_charge_cycle") is not None:
        raise PatrolWorkOrderError("succeeded_with_unsealed_charge_cycle")


def create_work_order(
    *,
    work_order_id: str,
    stations: list[dict],
    map_revision: str,
    reserve_soc_pct: float = 20.0,
    target_resume_soc_pct: float = 80.0,
    min_charge_current_a: float = 4.0,
    min_charge_samples: int = 3,
    arrival_tolerance_m: float = 0.15,
    max_dock_reseat_attempts: int = 2,
    frame_id: str = "map",
) -> dict:
    if not isinstance(work_order_id, str) or not work_order_id.strip():
        raise PatrolWorkOrderError("invalid_work_order_id")
    if not isinstance(map_revision, str) or not map_revision.strip():
        raise PatrolWorkOrderError("invalid_map_revision")
    if not isinstance(stations, list) or not stations:
        raise PatrolWorkOrderError("empty_work_order_stations")
    if "/" in work_order_id:
        raise PatrolWorkOrderError("ambiguous_work_order_id")
    if not _identity(frame_id) or not _finite_number(arrival_tolerance_m) or arrival_tolerance_m <= 0:
        raise PatrolWorkOrderError("invalid_station_observation_policy")
    if (type(min_charge_samples) is not int or min_charge_samples < 1
            or not _finite_number(min_charge_current_a) or min_charge_current_a <= 0
            or not _finite_number(target_resume_soc_pct) or not 0 < target_resume_soc_pct <= 100
            or type(max_dock_reseat_attempts) is not int or max_dock_reseat_attempts < 0):
        raise PatrolWorkOrderError("invalid_charge_policy")
    norm_stations = []
    seen = set()
    for st in stations:
        sid = st.get("station_id")
        if not isinstance(sid, str) or not sid.strip() or "/" in sid or sid.strip() in seen:
            raise PatrolWorkOrderError(f"invalid_or_duplicate_station:{sid!r}")
        seen.add(sid.strip())
        leg_cost = float(st.get("estimated_leg_soc_pct", 8.0))
        if not math.isfinite(leg_cost) or leg_cost < 0:
            raise PatrolWorkOrderError(f"invalid_leg_cost:{sid}")
        norm_stations.append({
            "station_id": sid.strip(),
            "x_m": float(st["x_m"]),
            "y_m": float(st["y_m"]),
            "estimated_leg_soc_pct": leg_cost,
        })
    record = {
        "schema": SCHEMA,
        "work_order_id": work_order_id.strip(),
        "state": "PENDING",
        "map_revision": map_revision.strip(),
        "map_revision_history": [{"revision": map_revision.strip(), "reason": "initial"}],
        "policy": {
            "reserve_soc_pct": float(reserve_soc_pct),
            "target_resume_soc_pct": float(target_resume_soc_pct),
            "min_charge_current_a": float(min_charge_current_a),
            "min_charge_samples": int(min_charge_samples),
            "arrival_tolerance_m": float(arrival_tolerance_m),
            "frame_id": frame_id,
            "max_dock_reseat_attempts": int(max_dock_reseat_attempts),
        },
        "stations": norm_stations,
        "completed_stations": [],
        "cursor_index": 0,
        "active_operation": None,
        "pending_charge_cycle": None,
        "charge_cycles": [],
        "fault_events": [],
        "interventions": [],
        "llm_calls": 0,
    }
    return seal_work_order(record)


def _finite_number(value) -> bool:
    return (type(value) is int and abs(value) < 2**63) or (type(value) is float and math.isfinite(value))


def _identity(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip())


def station_clock(packet: dict) -> dict:
    """Freeze the observer identity and its current acquisition clock, never the caller's wall time."""
    if (not isinstance(packet, dict) or not _identity(packet.get("source_id"))
            or not _identity(packet.get("clock_id")) or type(packet.get("stamp_ns")) is not int
            or not 0 <= packet["stamp_ns"] < 2**63):
        raise PatrolWorkOrderError("station_observer_clock_invalid")
    return {key: packet[key] for key in ("source_id", "clock_id", "stamp_ns")}


def check_station_receipt(active: dict, receipt: dict, tolerance_m: float) -> None:
    """Require the original controller's result, independently of later pose evidence."""
    if not isinstance(receipt, dict) or any(
            receipt.get(k) != active[k] for k in ("operation_id", "station_id", "map_revision")):
        raise PatrolWorkOrderError("station_receipt_identity_mismatch")
    fence = station_clock(active.get("observation_fence"))
    if (receipt.get("state") != "SUCCEEDED" or receipt.get("witness_verified") is not True
            or type(receipt.get("stopped_quiet_samples")) is not int or receipt["stopped_quiet_samples"] < 3
            or not _finite_number(receipt.get("controller_residual_m"))
            or not 0 <= receipt["controller_residual_m"] <= tolerance_m):
        raise PatrolWorkOrderError("station_receipt_unverified")
    if (not _identity(receipt.get("source_id")) or receipt["source_id"] == fence["source_id"]
            or receipt.get("clock_id") != fence["clock_id"] or type(receipt.get("terminal_ns")) is not int
            or receipt["terminal_ns"] <= fence["stamp_ns"]):
        raise PatrolWorkOrderError("station_receipt_lineage_mismatch")


def verify_station_observation(*, active: dict, station: dict, receipt: dict, observation: dict,
                               clock: dict, policy: dict) -> dict:
    """Validate a separately acquired three-frame packet, and retain only its verified fields."""
    tolerance = policy["arrival_tolerance_m"]
    now = station_clock(clock)
    if not isinstance(observation, dict) or not _identity(observation.get("witness_id")):
        raise PatrolWorkOrderError("station_observation_missing")
    if (any(observation.get(k) != active[k] for k in ("operation_id", "station_id", "map_revision"))
            or any(not (observation.get(k) == now[k] == active["observation_fence"][k])
                   for k in ("source_id", "clock_id"))
            or observation.get("frame_id") != policy.get("frame_id", "map")):
        raise PatrolWorkOrderError("station_observation_lineage_mismatch")
    samples = observation.get("samples")
    if not isinstance(samples, list) or len(samples) != 3:
        raise PatrolWorkOrderError("station_observation_count_invalid")
    lower_bound = receipt["terminal_ns"]
    checked = []
    for sample in samples:
        if (not isinstance(sample, dict) or type(sample.get("stamp_ns")) is not int
                or not lower_bound < sample["stamp_ns"] <= now["stamp_ns"]
                or now["stamp_ns"] - sample["stamp_ns"] > 500_000_000):
            raise PatrolWorkOrderError("station_observation_outside_window")
        lower_bound = sample["stamp_ns"]
        if any(not _finite_number(sample.get(k)) or abs(sample[k]) > 0.02
               for k in ("speed_mps", "angular_rad_s")):
            raise PatrolWorkOrderError("station_observation_moving")
        xy = sample.get("xy")
        if (not isinstance(xy, list) or len(xy) != 2 or not all(map(_finite_number, xy))
                or math.dist(xy, (station["x_m"], station["y_m"])) > tolerance):
            raise PatrolWorkOrderError("station_observation_outside_target")
        checked.append({k: sample[k] for k in ("stamp_ns", "xy", "speed_mps", "angular_rad_s")})
    return {"witness_id": observation["witness_id"], "frame_id": observation["frame_id"],
            "source_id": now["source_id"], "clock_id": now["clock_id"], "checked_ns": now["stamp_ns"],
            "dispatch_floor_ns": active["observation_fence"]["stamp_ns"], "samples": checked}


def evaluate_energy_and_dock_gate(
    *,
    soc_pct: float,
    next_leg_soc_pct: float,
    reserve_soc_pct: float,
    charging_bays: list[dict],
) -> dict:
    """Deterministically decide whether to proceed to next station or divert to an available bay."""
    soc = float(soc_pct)
    leg_cost = float(next_leg_soc_pct)
    reserve = float(reserve_soc_pct)
    if not (math.isfinite(soc) and math.isfinite(leg_cost) and math.isfinite(reserve)):
        return {"action": "HUMAN_INTERVENTION_REQUIRED", "reason": "invalid_energy_telemetry", "selected_bay": None}
    projected = round(soc - leg_cost, 4)
    if projected >= reserve:
        return {
            "action": "PROCEED",
            "reason": "sufficient_projected_soc",
            "projected_soc_pct": projected,
            "selected_bay": None,
        }

    skipped = []
    candidates = []
    for bay in charging_bays or ():
        bay_id = str(bay.get("bay_id") or "")
        status = str(bay.get("status") or "").upper()
        dist = float(bay.get("distance_m", float("inf")))
        dock_cost = float(bay.get("dock_soc_pct", 2.0))
        if not bay_id or "/" in bay_id or not math.isfinite(dist) or not math.isfinite(dock_cost):
            continue
        if status != "AVAILABLE":
            skipped.append({"bay_id": bay_id, "status": status})
            continue
        if soc - dock_cost <= 0.0:
            skipped.append({"bay_id": bay_id, "status": "UNREACHABLE_LOW_SOC"})
            continue
        candidates.append((dist, bay_id, bay))
    candidates.sort(key=lambda item: (item[0], item[1]))
    if not candidates:
        return {
            "action": "HUMAN_INTERVENTION_REQUIRED",
            "reason": "no_available_reachable_charging_bay",
            "projected_soc_pct": projected,
            "selected_bay": None,
            "skipped_bays": skipped,
        }
    _, chosen_id, chosen = candidates[0]
    return {
        "action": "DIVERT_TO_CHARGE",
        "reason": "projected_soc_below_reserve",
        "projected_soc_pct": projected,
        "selected_bay": copy.deepcopy(chosen),
        "selected_bay_id": chosen_id,
        "skipped_bays": skipped,
    }


def verify_charge_completion(
    samples: list[dict],
    *,
    min_charge_current_a: float,
    min_samples: int,
    target_resume_soc_pct: float,
) -> dict:
    """Confirm physical charging using contact state + sustained positive current + target SoC."""
    if not isinstance(samples, list) or len(samples) < int(min_samples):
        return {"confirmed": False, "reason": "insufficient_charge_samples", "valid_consecutive_samples": 0}
    consecutive = 0
    contact_failures = 0
    low_current_samples = 0
    final_soc = None
    for s in samples:
        if not isinstance(s, dict):
            consecutive = 0
            continue
        contact = s.get("contact_engaged") is True
        cur = s.get("current_a")
        soc = s.get("soc_pct")
        try:
            cur_f = float(cur)
            soc_f = float(soc)
        except (TypeError, ValueError):
            consecutive = 0
            continue
        if not (math.isfinite(cur_f) and 0 <= soc_f <= 100):
            consecutive = 0
            continue
        final_soc = soc_f
        if not contact:
            contact_failures += 1
            consecutive = 0
            continue
        if cur_f < float(min_charge_current_a):
            low_current_samples += 1
            consecutive = 0
            continue
        consecutive += 1
    # A disconnected or invalid tail cannot certify sustained contact at the resume threshold.
    if consecutive < int(min_samples):
        reason = "contact_not_engaged" if contact_failures > 0 else "charging_current_below_threshold"
        return {
            "confirmed": False,
            "reason": reason,
            "valid_consecutive_samples": consecutive,
            "contact_failures": contact_failures,
            "low_current_samples": low_current_samples,
            "final_soc_pct": final_soc,
        }
    if final_soc is None or final_soc < float(target_resume_soc_pct):
        return {
            "confirmed": False,
            "reason": "target_resume_soc_not_reached",
            "valid_consecutive_samples": consecutive,
            "final_soc_pct": final_soc,
        }
    return {
        "confirmed": True,
        "reason": "physical_charge_confirmed",
        "valid_consecutive_samples": consecutive,
        "final_soc_pct": final_soc,
    }


def euclidean_error_m(pose_a: dict, pose_b: dict) -> float:
    dx = float(pose_a["x_m"]) - float(pose_b["x_m"])
    dy = float(pose_a["y_m"]) - float(pose_b["y_m"])
    return math.hypot(dx, dy)


def _charge_history_matches(work_order: dict, starts: list[dict]) -> bool:
    """Check each sealed cycle's ordered side effects against this controller's start stream."""
    wid = work_order["work_order_id"]
    expected = []
    for index, cycle in enumerate(work_order["charge_cycles"], start=1):
        bay = cycle.get("bay_id")
        anchor = cycle.get("station_anchor")
        if not isinstance(anchor, dict):
            return False
        cursor = anchor.get("cursor_index")
        if type(cursor) is not int or not 0 <= cursor <= work_order["cursor_index"] or cursor >= len(work_order["stations"]):
            return False
        if anchor != charge_station_anchor(work_order, cursor):
            return False
        attempts = cycle.get("attempts_used")
        if (cycle.get("cycle_index") != index or not isinstance(bay, str) or not bay
                or type(attempts) is not int
                or not 1 <= attempts <= 1 + work_order["policy"]["max_dock_reseat_attempts"]
                or cycle.get("contact_and_current_confirmed") is not True
                or cycle.get("undock_verified") is not True):
            return False
        dock = charge_operation_id(wid, index, "dock", bay)
        undock = charge_operation_id(wid, index, "undock", bay)
        if cycle.get("dock_operation_id") != dock or cycle.get("undock_operation_id") != undock:
            return False
        expected.append((cursor, "dock", dock, bay))
        for attempt in range(1, attempts):
            expected.append((cursor, "dock", charge_operation_id(wid, index, f"reseat_{attempt}", bay), bay))
        expected.append((cursor, "undock", undock, bay))
    actual = []
    seen_legs = 0
    for row in starts:
        op = row["operation_id"]
        if op.startswith(f"{wid}/charge/"):
            actual.append((seen_legs, row.get("kind"), op, row.get("bay_id")))
        else:
            seen_legs += 1
    return actual == expected


def audit_work_order_completion(
    *,
    work_order: dict,
    controller_dispatches: list[dict],
    external_truth_by_op: dict[str, dict],
) -> dict:
    """Independent 3-stream audit answering the four long-horizon deployment questions:
    1. Were any completed stations re-executed?
    2. Were any remaining stations missed?
    3. How many human interventions occurred?
    4. Is every station and final terminal pose confirmed by external ground truth?
    """
    verify_work_order_integrity(work_order)
    tol = float(work_order["policy"]["arrival_tolerance_m"])
    station_ids = [s["station_id"] for s in work_order["stations"]]
    station_targets = {s["station_id"]: s for s in work_order["stations"]}

    # Count actual physical motion starts per operation_id from the independent controller ledger
    wid = work_order["work_order_id"]
    starts = [row for row in controller_dispatches or ()
              if row.get("motion_started") is True
              and str(row.get("operation_id", "")).startswith((f"{wid}/leg/", f"{wid}/charge/"))]
    starts_by_op: dict[str, int] = {}
    for row in starts:
        op_id = row["operation_id"]
        starts_by_op[op_id] = starts_by_op.get(op_id, 0) + 1

    duplicate_ops = {op: cnt for op, cnt in starts_by_op.items() if cnt > 1}
    station_op_ids = {s_id: station_operation_id(work_order["work_order_id"], s_id) for s_id in station_ids}
    reexecuted_stations = [
        s_id for s_id, op_id in station_op_ids.items() if starts_by_op.get(op_id, 0) > 1
    ]

    completed_ids = [c["station_id"] for c in work_order["completed_stations"]]
    missed_stations = [s_id for s_id in station_ids if s_id not in set(completed_ids)]
    observed_stations = [(row["operation_id"], row.get("station_id"), row.get("map_revision")) for row in starts
                         if row.get("kind") == "station" or row["operation_id"].startswith(f"{wid}/leg/")]
    expected_stations = [(station_op_ids[c["station_id"]], c["station_id"], c.get("map_revision"))
                         for c in work_order["completed_stations"]]
    station_starts_verified = (
        bool(starts)
        and observed_stations == expected_stations
        and all(row.get("kind") == "station" for row in starts if row["operation_id"].startswith(f"{wid}/leg/"))
        and all(c.get("operation_id") == op_id and revision and c.get("witness_verified") is True
                for c, (op_id, _, revision) in zip(work_order["completed_stations"], expected_stations))
    )

    station_truth_checks = []
    all_truth_verified = True
    for s_id in station_ids:
        op_id = station_op_ids[s_id]
        truth = (external_truth_by_op or {}).get(op_id)
        if not isinstance(truth, dict):
            all_truth_verified = False
            station_truth_checks.append({
                "station_id": s_id,
                "operation_id": op_id,
                "truth_present": False,
                "truth_error_m": None,
                "within_tolerance": False,
            })
            continue
        position_valid = all(_finite_number(truth.get(k)) for k in ("x_m", "y_m"))
        err_m = euclidean_error_m(truth, station_targets[s_id]) if position_valid else None
        quiet = truth.get("stopped_quiet_samples")
        ok = err_m is not None and err_m <= tol and type(quiet) is int and quiet >= 3
        if not ok:
            all_truth_verified = False
        station_truth_checks.append({
            "station_id": s_id,
            "operation_id": op_id,
            "truth_present": True,
            "truth_error_m": err_m,
            "stopped_quiet_samples": quiet if type(quiet) is int else None,
            "within_tolerance": ok,
        })

    final_check = station_truth_checks[-1] if station_truth_checks else None
    charge_cycles = work_order.get("charge_cycles") or []
    pending_charge = work_order.get("pending_charge_cycle")
    dock_ops = {
        str(row.get("operation_id"))
        for row in starts
        if row.get("kind") == "dock" and row.get("motion_started") is True and row.get("operation_id")
    }
    undock_ops = {
        str(row.get("operation_id"))
        for row in starts
        if row.get("kind") == "undock" and row.get("motion_started") is True and row.get("operation_id")
    }
    charge_cycles_verified = bool(starts) and pending_charge is None and _charge_history_matches(work_order, starts)

    missing_controller_stream = bool(completed_ids or charge_cycles) and not starts
    missing_completed_truth = any(
        not check["truth_present"]
        for check in station_truth_checks
        if check["station_id"] in set(completed_ids)
    )
    missing_charge_anchors = [c.get("cycle_index") for c in charge_cycles if "station_anchor" not in c]
    insufficient_evidence = missing_controller_stream or missing_completed_truth or bool(missing_charge_anchors)

    passed = (
        not insufficient_evidence
        and work_order["state"] == "SUCCEEDED"
        and len(reexecuted_stations) == 0
        and len(duplicate_ops) == 0
        and len(missed_stations) == 0
        and station_starts_verified
        and all_truth_verified
        and charge_cycles_verified
    )
    audit_verdict = (
        "INSUFFICIENT_EVIDENCE" if insufficient_evidence else ("PASSED" if passed else "FAILED")
    )

    return {
        "work_order_id": work_order["work_order_id"],
        "work_order_state": work_order["state"],
        "audit_verdict": audit_verdict,
        "missing_charge_anchor_cycles": missing_charge_anchors,
        "audit_passed": passed,
        "insufficient_evidence": insufficient_evidence,
        "controller_start_stream_present": bool(starts),
        "station_starts_verified": station_starts_verified,
        "completed_station_reexecutions": len(reexecuted_stations),
        "reexecuted_stations": reexecuted_stations,
        "duplicate_motion_dispatches": sum(cnt - 1 for cnt in duplicate_ops.values()),
        "duplicate_operation_ids": sorted(duplicate_ops),
        "missed_stations": missed_stations,
        "completed_station_count": len(completed_ids),
        "total_station_count": len(station_ids),
        "human_interventions": len(work_order.get("interventions") or []),
        "intervention_reasons": [i.get("reason") for i in (work_order.get("interventions") or [])],
        "charge_cycle_count": len(charge_cycles),
        "dock_dispatch_count": len(dock_ops),
        "undock_dispatch_count": len(undock_ops),
        "pending_charge_cycle_present": pending_charge is not None,
        "charge_cycles_verified": charge_cycles_verified,
        "external_truth_all_verified": all_truth_verified,
        "final_station_truth_error_m": final_check["truth_error_m"] if final_check else None,
        "final_station_truth_verified": bool(final_check and final_check["within_tolerance"]),
        "station_truth_checks": station_truth_checks,
        "llm_calls": int(work_order.get("llm_calls", 0)),
    }
