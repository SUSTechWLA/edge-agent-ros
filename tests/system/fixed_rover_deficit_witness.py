"""External Gazebo witness for SDD-059 AC-36/AC-37 Case 2:
Robot relocates across reachable views first, hits obstacle-bounded reachability exhaustion,
locks chassis with independent standstill proof, prompts human for a concrete missing board angle,
auto-ingests tilted board pose(s) into the same task_id, and verifies held-out extrinsics.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
from urllib.parse import urlencode
import uuid

from fixed_rover_calibration_witness import (
    TERMINAL,
    angle,
    archive,
    camera_transform_error,
    container,
    docker,
    geometry_witness,
    motion_evidence,
    owner_evidence,
    read_json,
    save,
    world_pose,
)


def _quat_from_rpy(roll: float, pitch: float, yaw: float) -> list[float]:
    cr, sr = math.cos(roll * 0.5), math.sin(roll * 0.5)
    cp, sp = math.cos(pitch * 0.5), math.sin(pitch * 0.5)
    cy, sy = math.cos(yaw * 0.5), math.sin(yaw * 0.5)
    return [
        sr * cp * cy - cr * sp * sy,
        cr * sp * cy + sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
        cr * cp * cy + sr * sp * sy,
    ]


def _set_board_pose(sim: str, xyz: list[float], rpy_deg: tuple[float, float, float]) -> dict:
    r, p, y = (math.radians(v) for v in rpy_deg)
    qx, qy, qz, qw = _quat_from_rpy(r, p, y)
    py_code = (
        "import json; "
        "from gz.transport13 import Node; "
        "from gz.msgs10.pose_pb2 import Pose; "
        "from gz.msgs10.boolean_pb2 import Boolean; "
        f"req=Pose(name='calibration_board'); "
        f"req.position.x={xyz[0]}; req.position.y={xyz[1]}; req.position.z={xyz[2]}; "
        f"req.orientation.x={qx}; req.orientation.y={qy}; req.orientation.z={qz}; req.orientation.w={qw}; "
        "ok,rep=Node().request('/world/fixed_calibration/set_pose',req,Pose,Boolean,5000); "
        "assert ok and rep.data, 'set_pose failed'; "
        "print(json.dumps({'accepted':True,'xyz':[" + ",".join(map(str, xyz)) + "],'rpy_deg':[" + ",".join(map(str, rpy_deg)) + "]}))"
    )
    out = docker("exec", sim, "bash", "-lc", f'source /opt/ros/jazzy/setup.bash && python3 -c "{py_code}"', timeout=20)
    return json.loads(out.splitlines()[-1])


def _controller_lock_state(controller: str) -> bool:
    script = (
        "import json, sqlite3; "
        "db=sqlite3.connect('file:/state/physical.sqlite?mode=ro', uri=True); "
        "row=db.execute(\"SELECT locked FROM operator_locks WHERE resource='rover.base'\").fetchone(); "
        "print(json.dumps({'locked': bool(row and row[0])}))"
    )
    return bool(json.loads(docker("exec", controller, "python3", "-c", script))["locked"])


def run(args) -> bool:
    project = args.project
    sim, session, console, agent, controller = [
        container(project, svc)
        for svc in ("fixed-sim", "calibration-session", "console", "agent", "view-controller")
    ]
    port = docker("port", console, "8080/tcp")
    origin = "http://" + port
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=False)

    initial = world_pose(sim, True)
    geometry_witness(sim, out)
    task_id = args.task_id or ("fixed-cal-" + uuid.uuid4().hex[:16])
    requested = {"id": task_id, "text": args.task_text}
    save(out / "request.json", requested)
    save(out / "site.json", {"project": project, "console": origin, "start_pose": initial,
                             "utc": datetime.now(timezone.utc).isoformat()})

    accepted = read_json(origin, "/agent/tasks", requested)
    if (accepted["id"], accepted["text"]) != (task_id, requested["text"]):
        raise ValueError("task submission identity mismatch")

    # Pre-planned distinct tilt poses (roll, pitch, yaw in world frame; board faces -X toward rover at [3.1, 0, 0.5])
    # In Gazebo world, board local +X is depth away from rover (+world X), local Y is -world Y, local Z is -world Z:
    # Pitching around world Y tilts top edge toward/away from rover; yawing around world Z angles left/right edge!
    tilt_schedule = [
        (0.0, -12.0, -16.0),
        (0.0, 12.0, 15.0),
        (0.0, -10.0, 16.0),
        (0.0, 10.0, -14.0),
    ]
    board_xyz = list(initial["board"]["position_m"])
    operator_actions: list[dict] = []
    zone_clears: list[dict] = []
    handled_ops: set[str] = set()
    handled_zone_clears: set[int] = set()
    poses = [initial]
    last_key = None
    deadline = time.monotonic() + args.timeout

    while time.monotonic() < deadline:
        task = read_json(origin, "/agent/tasks?" + urlencode({"id": task_id, "limit": 1}))
        status = read_json(origin, "/api/calibration-status")
        pose = world_pose(sim, True)
        if pose["stamp_ns"] > poses[-1]["stamp_ns"]:
            poses.append(pose)

        step_tool = task["steps"][-1]["tool"] if task["steps"] else None
        key = (task["state"], task["cursor"], step_tool, status.get("phase"))
        if key != last_key:
            print(task_id, *key, status.get("message", ""), flush=True)
            save(out / "task.json", task)
            last_key = key

        fb = status.get("capture_feedback") or {}
        need_zone_clear = bool(status.get("operator_zone_clear_required") or fb.get("operator_zone_clear_required"))
        if (task["state"] == "BLOCKED"
                and task.get("can_retry") is True
                and status.get("task_id") == task_id
                and need_zone_clear
                and task["cursor"] not in handled_zone_clears):
            if not _controller_lock_state(controller):
                raise ValueError("chassis operator lock was released before explicit operator zone-clear confirmation")
            if operator_actions:
                assist_rover_pos = operator_actions[-1]["rover_pose_at_prompt"]
                if math.dist(pose["position_m"], assist_rover_pos) > 0.02:
                    raise ValueError("rover moved while operator was handling board or before zone-clear confirmation")
            clear_res = read_json(origin, "/api/calibration-zone-clear", {"task_id": task_id, "confirmed": True})
            if _controller_lock_state(controller):
                raise ValueError("chassis operator lock remained engaged after explicit zone-clear confirmation")
            retry_res = read_json(origin, "/agent/retry", {"id": task_id})
            zc_record = {
                "cursor": task["cursor"],
                "rover_pose_at_clear": pose["position_m"],
                "lock_before_clear": True,
                "lock_after_clear": False,
                "zone_clear_receipt": clear_res,
                "retry_state": retry_res.get("state"),
            }
            zone_clears.append(zc_record)
            handled_zone_clears.add(task["cursor"])
            save(out / "zone-clears.json", zone_clears)
            print(task_id, "operator exited motion zone & re-authorized motion at cursor", task["cursor"], flush=True)
            time.sleep(0.8)
            continue

        if task["state"] in TERMINAL:
            break
        active_op = status.get("active_operation")
        if (status.get("task_id") == task_id
                and status.get("phase") == "WAITING_FOR_TILT"
                and active_op
                and active_op not in handled_ops):
            # Verify: (1) robot already executed at least 1 verified relocation, (2) standstill verified, (3) chassis locked!
            moves_so_far = motion_evidence(task)
            if not moves_so_far or not all(m["verified"] for m in moves_so_far):
                raise ValueError("human board tilt requested without verified prior robot relocation and standstill")
            if not _controller_lock_state(controller):
                raise ValueError("chassis operator lock is not engaged in ViewLedger during WAITING_FOR_TILT")
            rpy = tilt_schedule[len(operator_actions) % len(tilt_schedule)]
            applied = _set_board_pose(sim, board_xyz, rpy)
            record = {
                "operation_id": active_op,
                "guidance": fb.get("guidance") or status.get("message"),
                "operator_deficit": fb.get("operator_deficit"),
                "controller_locked": True,
                "rover_pose_at_prompt": pose["position_m"],
                "applied_board_pose": applied,
            }
            operator_actions.append(record)
            handled_ops.add(active_op)
            save(out / "operator-assists.json", operator_actions)
            print(active_op, "operator adjusted board:", rpy, flush=True)

        time.sleep(0.8)

    if task["state"] not in TERMINAL:
        raise TimeoutError(f"task {task_id} did not terminate within {args.timeout}s")

    owners = owner_evidence(controller, task)
    save(out / "physical-owner.json", owners)
    captured = archive(session, task_id, out)
    truth = json.loads(docker("exec", sim, "python3", "/fixture/fixed_rover_world.py", "truth", "/tmp/fixed-calibration/world.sdf"))
    save(out / "mount-truth.json", truth)
    errors = {role: camera_transform_error(tf, truth) for role, tf in (captured.get("transforms") or {}).items()}
    moves = motion_evidence(task)
    pub = json.loads((out / "spatial-publication.json").read_bytes()) if (out / "spatial-publication.json").is_file() else {}
    prov = pub.get("sample_provenance") or []

    moved = max(math.dist(p["position_m"], initial["position_m"]) for p in poses) > 0.05
    has_relocation_sample = any(r.get("source_kind") == "robot_relocation" for r in prov)
    has_operator_sample = any(r.get("source_kind") == "operator_board_assist" for r in prov)

    summary = {
        "task_id": task_id,
        "terminal": task["state"],
        "model": task.get("provider"),
        "actual_pose_changed": moved,
        "physical_steps": len(moves),
        "all_physical_stops_verified": bool(moves) and all(m["verified"] for m in moves),
        "operator_assists_count": len(operator_actions),
        "operator_assists": operator_actions,
        "zone_clears_count": len(zone_clears),
        "zone_clears": zone_clears,
        "sample_provenance": prov,
        "mount_errors": errors,
        "revision": captured.get("revision"),
        "passed": bool(
            task["state"] == "SUCCEEDED"
            and moved
            and moves and all(m["verified"] for m in moves)
            and len(operator_actions) >= 1
            and has_relocation_sample
            and has_operator_sample
            and errors and all(e["within_limits"] for e in errors.values())
        ),
    }
    save(out / "summary.json", summary)
    print(json.dumps({k: summary[k] for k in ("task_id", "terminal", "physical_steps", "operator_assists_count", "passed")}, ensure_ascii=False), flush=True)
    return summary["passed"]


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", default="edge-fixed-cal")
    cli.add_argument("--timeout", type=int, default=900)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--task-id")
    cli.add_argument("--task-text", default="帮我标定当前传感器")
    raise SystemExit(0 if run(cli.parse_args()) else 1)
