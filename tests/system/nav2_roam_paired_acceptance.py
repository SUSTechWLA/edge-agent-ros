"""SDD-097 System Acceptance: Paired ROAM vs Real Nav2 Read-Only Benchmark + Ackermann UGV Validation.

Host invocation (launches isolated Docker container with real ROS 2 Nav2 planner_server):
    python tests/system/nav2_roam_paired_acceptance.py \
        --image edge-agent-ros/nav2-planner:jazzy \
        --output artifacts/verification/sdd097-nav2-roam-20261209/paired-benchmark.json

Strict read-only guarantees verified by a live ROS 2 receiver node inside the same ROS domain:
    - /cmd_vel messages == 0 and publishers == 0
    - /edge/cmd_vel_raw messages == 0
    - /edge/submit_path service servers == 0
    - motion Action servers (/edge/navigate_to, /edge/navigate_path, /navigate_to_pose, /follow_path) == 0
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts.nav2_planner import (
    BUILTIN_VEHICLE_PROFILES,
    NAV2_BACKEND_ID,
    ROAM_BACKEND_ID,
    canonical_map_digest,
    check_planner_capability,
    validate_candidate_path,
)
from exploration.survey_route import route
from exploration.survey_session import Survey
from navigation.ackermann_planner import simulate_ackermann_bicycle


def _make_grid(w: int, h: int, res: float = 0.2, ox: float = 0.0, oy: float = 0.0, frame: str = "map", fill: int = 0) -> dict[str, Any]:
    return {
        "frame": frame,
        "resolution": res,
        "width": w,
        "height": h,
        "origin": [ox, oy, 0.0],
        "cells": [fill] * (w * h),
    }


def _fill_rect(grid: dict[str, Any], x0: float, y0: float, x1: float, y1: float, val: int = 100) -> None:
    res = grid["resolution"]
    ox, oy = grid["origin"][0], grid["origin"][1]
    w, h = grid["width"], grid["height"]
    for gy in range(h):
        wy = oy + (gy + 0.5) * res
        if not (y0 <= wy <= y1):
            continue
        for gx in range(w):
            wx = ox + (gx + 0.5) * res
            if x0 <= wx <= x1:
                grid["cells"][gy * w + gx] = val


def _polyline_len(pts: list[list[float]] | None) -> float:
    if not pts or len(pts) < 2:
        return 0.0
    return round(sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])), 4)


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = (len(s) - 1) * (p / 100.0)
    lo = int(math.floor(idx))
    hi = min(len(s) - 1, int(math.ceil(idx)))
    if lo == hi:
        return round(s[lo], 3)
    return round(s[lo] + (s[hi] - s[lo]) * (idx - lo), 3)


def _fresh_loc(frame: str = "map", stamp_ns: int = 10_000_000_000) -> dict[str, Any]:
    return {
        "frame": frame,
        "stamp_ns": stamp_ns,
        "epoch": "sdd097-paired-epoch-1",
        "transform_source": "map_odom_tf",
        "fresh": True,
    }


def _build_paired_scenarios() -> list[dict[str, Any]]:
    """Build 6 deterministic paired positive scenarios with identical constraints for ROAM & Nav2."""
    scenarios: list[dict[str, Any]] = []

    # 1. Open space with partial live observation window (demonstrates global candidate vs live prefix separation)
    g1 = _make_grid(60, 40, res=0.2)  # 12m x 8m
    live1 = _make_grid(60, 40, res=0.2, fill=-1)
    _fill_rect(live1, 0.0, 0.0, 6.2, 8.0, 0)  # only left 6.2m positively observed
    scenarios.append({
        "id": "open_space",
        "description": "12m x 8m open yard with partial live observation window [0..6.2m]",
        "expected_reachable": True,
        "published_grid": g1,
        "live_grid": live1,
        "observed_prefix": True,
        "start_pose": [1.4, 4.0, 0.0],
        "goal_pose": [10.4, 4.0, 0.0],
        "bounds": [0.0, 0.0, 12.0, 8.0],
        "avoid": [],
        "semantic_layers": None,
        "map_id": "sdd097_open",
        "map_revision": "rev-open-1",
    })

    # 2. Narrow door (wall at x=[5.8..6.2] with 1.15m doorway at y=[3.42..4.58])
    g2 = _make_grid(60, 40, res=0.2)
    _fill_rect(g2, 5.8, 0.0, 6.2, 3.4, 100)
    _fill_rect(g2, 5.8, 4.6, 6.2, 8.0, 100)
    scenarios.append({
        "id": "narrow_door",
        "description": "1.2m doorway centered at y=4.0m with LingAo footprint 0.28m + margin 0.08m",
        "expected_reachable": True,
        "published_grid": g2,
        "live_grid": g2,
        "observed_prefix": False,
        "start_pose": [1.6, 2.0, 0.0],
        "goal_pose": [10.2, 6.0, 0.0],
        "bounds": [0.0, 0.0, 12.0, 8.0],
        "avoid": [],
        "semantic_layers": None,
        "map_id": "sdd097_narrow_door",
        "map_revision": "rev-door-1",
    })

    # 3. Stairs (unsteppable for wheeled) with upper ramp detour
    g3 = _make_grid(60, 40, res=0.2)
    n3 = 60 * 40
    steppable3 = [1.0] * n3
    preferred3 = [0.4] * n3
    risk3 = [0.0] * n3
    for gy in range(40):
        wy = (gy + 0.5) * 0.2
        for gx in range(60):
            wx = (gx + 0.5) * 0.2
            idx = gy * 60 + gx
            if 5.2 <= wx <= 6.8 and wy <= 5.2:
                steppable3[idx] = 0.05  # stairs hard veto for wheeled
                preferred3[idx] = 0.95  # soft preference must NOT override hard veto
            elif wy >= 5.6:
                preferred3[idx] = 0.92  # smooth ramp corridor
    sem3 = {
        "traversable": [1.0] * n3,
        "risk": risk3,
        "preferred": preferred3,
        "steppable": steppable3,
        "stamp_ns": 10_000_000_000,
        "valid_until_ns": 70_000_000_000,
        "source_ref": "b" * 64,
        "min_steppable": 0.75,
        "locomotion_profile": "lingao_wheeled",
    }
    scenarios.append({
        "id": "stairs_with_ramp_detour",
        "description": "Direct corridor blocked by unsteppable stairs (steppable=0.05); upper ramp y>=5.6m clear",
        "expected_reachable": True,
        "published_grid": g3,
        "live_grid": g3,
        "observed_prefix": False,
        "start_pose": [1.6, 2.6, 0.0],
        "goal_pose": [10.4, 2.6, 0.0],
        "bounds": [0.0, 0.0, 12.0, 8.0],
        "avoid": [],
        "semantic_layers": sem3,
        "stamp_ns": 10_000_000_000,
        "map_id": "sdd097_stairs_ramp",
        "map_revision": "rev-stairs-1",
    })

    # 4. Keepout avoid zone blocking straight chord
    g4 = _make_grid(60, 40, res=0.2)
    scenarios.append({
        "id": "keepout_avoid_zone",
        "description": "Circular keepout region center=[6.0, 4.0] r=1.1m blocking direct path",
        "expected_reachable": True,
        "published_grid": g4,
        "live_grid": g4,
        "observed_prefix": False,
        "start_pose": [1.6, 4.0, 0.0],
        "goal_pose": [10.4, 4.0, 0.0],
        "bounds": [0.0, 0.0, 12.0, 8.0],
        "avoid": [{"center": [6.0, 4.0], "radius": 1.1}],
        "semantic_layers": None,
        "map_id": "sdd097_keepout",
        "map_revision": "rev-keepout-1",
    })

    # 5. Temporary live obstacle (published map clear; live scan blocks center corridor)
    g5 = _make_grid(60, 40, res=0.2)
    live5 = _make_grid(60, 40, res=0.2)
    _fill_rect(live5, 5.4, 2.6, 6.6, 5.4, 100)
    scenarios.append({
        "id": "dynamic_live_obstacle",
        "description": "Published map clear; live scan introduces temporary obstacle at x=[5.4..6.6], y=[2.6..5.4]",
        "expected_reachable": True,
        "published_grid": g5,
        "live_grid": live5,
        "observed_prefix": False,
        "start_pose": [1.6, 4.0, 0.0],
        "goal_pose": [10.4, 4.0, 0.0],
        "bounds": [0.0, 0.0, 12.0, 8.0],
        "avoid": [],
        "semantic_layers": None,
        "map_id": "sdd097_live_obs",
        "map_revision": "rev-live-1",
    })

    # 6. Unreachable goal sealed inside walled box
    g6 = _make_grid(60, 40, res=0.2)
    _fill_rect(g6, 8.0, 2.0, 8.4, 6.0, 100)
    _fill_rect(g6, 11.2, 2.0, 11.6, 6.0, 100)
    _fill_rect(g6, 8.0, 2.0, 11.6, 2.4, 100)
    _fill_rect(g6, 8.0, 5.6, 11.6, 6.0, 100)
    scenarios.append({
        "id": "unreachable_goal",
        "description": "Goal sealed inside closed obstacle enclosure; both backends must cleanly report unreachable",
        "expected_reachable": False,
        "published_grid": g6,
        "live_grid": g6,
        "observed_prefix": False,
        "start_pose": [1.6, 4.0, 0.0],
        "goal_pose": [9.8, 4.0, 0.0],
        "bounds": [0.0, 0.0, 12.0, 8.0],
        "avoid": [],
        "semantic_layers": None,
        "map_id": "sdd097_unreachable",
        "map_revision": "rev-unreach-1",
    })
    return scenarios


def _start_ros_zero_motion_monitor():
    """Start a real ROS 2 subscriber & graph monitor verifying ZERO motion outputs across the domain."""
    import rclpy
    from rclpy.node import Node
    from rclpy.executors import SingleThreadedExecutor
    from geometry_msgs.msg import Twist

    if not rclpy.ok():
        rclpy.init()

    state = {
        "cmd_vel_msgs": 0,
        "edge_cmd_vel_raw_msgs": 0,
        "max_cmd_vel_publishers": 0,
        "max_submit_path_servers": 0,
        "max_motion_action_servers": 0,
        "observed_action_servers": set(),
        "samples": 0,
    }
    lock = threading.Lock()
    stop_evt = threading.Event()

    class _Monitor(Node):
        def __init__(self):
            super().__init__("sdd097_zero_motion_monitor")
            self.create_subscription(Twist, "/cmd_vel", self._on_cmd, 10)
            self.create_subscription(Twist, "/edge/cmd_vel_raw", self._on_raw, 10)

        def _on_cmd(self, _msg):
            with lock:
                state["cmd_vel_msgs"] += 1

        def _on_raw(self, _msg):
            with lock:
                state["edge_cmd_vel_raw_msgs"] += 1

        def poll_graph(self):
            pubs_cmd = len(self.get_publishers_info_by_topic("/cmd_vel"))
            pubs_raw = len(self.get_publishers_info_by_topic("/edge/cmd_vel_raw"))
            services = dict(self.get_service_names_and_types())
            submit_srv = 1 if "/edge/submit_path" in services else 0
            # ROS 2 actions expose <action>/_action/send_goal service
            actions = sorted(
                name[:-len("/_action/send_goal")]
                for name in services
                if name.endswith("/_action/send_goal")
            )
            forbidden_actions = [
                a for a in actions
                if a in ("/edge/navigate_to", "/edge/navigate_path", "/navigate_to_pose", "/follow_path", "/follow_waypoints")
            ]
            with lock:
                state["max_cmd_vel_publishers"] = max(state["max_cmd_vel_publishers"], pubs_cmd + pubs_raw)
                state["max_submit_path_servers"] = max(state["max_submit_path_servers"], submit_srv)
                state["max_motion_action_servers"] = max(state["max_motion_action_servers"], len(forbidden_actions))
                state["observed_action_servers"].update(actions)
                state["samples"] += 1

    node = _Monitor()
    exec_ = SingleThreadedExecutor()
    exec_.add_node(node)

    def _run():
        last_poll = 0.0
        while not stop_evt.is_set() and rclpy.ok():
            try:
                exec_.spin_once(timeout_sec=0.05)
                now = time.monotonic()
                if now - last_poll >= 0.25:
                    node.poll_graph()
                    last_poll = now
            except Exception:
                time.sleep(0.05)

    th = threading.Thread(target=_run, daemon=True)
    th.start()

    def _finish() -> dict[str, Any]:
        node.poll_graph()
        stop_evt.set()
        th.join(timeout=2.0)
        try:
            exec_.remove_node(node)
            node.destroy_node()
        except Exception:
            pass
        with lock:
            return {
                "cmd_vel_msg_count": state["cmd_vel_msgs"],
                "edge_cmd_vel_raw_msg_count": state["edge_cmd_vel_raw_msgs"],
                "max_cmd_vel_publisher_count": state["max_cmd_vel_publishers"],
                "edge_submit_path_service_count": state["max_submit_path_servers"],
                "motion_action_server_count": state["max_motion_action_servers"],
                "observed_action_servers": sorted(state["observed_action_servers"]),
                "graph_poll_samples": state["samples"],
                "strict_readonly_verified": (
                    state["cmd_vel_msgs"] == 0
                    and state["edge_cmd_vel_raw_msgs"] == 0
                    and state["max_cmd_vel_publishers"] == 0
                    and state["max_submit_path_servers"] == 0
                    and state["max_motion_action_servers"] == 0
                    and "/compute_path_to_pose" in state["observed_action_servers"]
                ),
            }

    return _finish


def _wait_bridge_ready(url: str, timeout_s: float = 35.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_state: Any = None
    while time.monotonic() < deadline:
        try:
            with urlopen(url.rstrip("/") + "/health", timeout=2.0) as r:
                data = json.loads(r.read().decode("utf-8"))
                last_state = data
                if data.get("ready") and data.get("read_only"):
                    return data
        except Exception as exc:
            last_state = str(exc)
        time.sleep(0.4)
    raise RuntimeError(f"Nav2 read-only bridge failed to become ready within {timeout_s}s: {last_state}")


def _dpkg_version(pkg: str) -> str:
    try:
        out = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", pkg], text=True, stderr=subprocess.DEVNULL)
        return out.strip()
    except Exception:
        return "unknown"


def _run_in_container(output_path: Path, steady_runs: int, git_sha: str, image_tag: str) -> int:
    # 1. Start static TF, real Nav2 planner_server, lifecycle_manager, and nav2_readonly_bridge
    procs: list[tuple[str, subprocess.Popen, Path]] = []
    config_file = "/opt/edge/capabilities/nav2-planner/config/nav2_readonly_planner.yaml"
    if not Path(config_file).exists():
        config_file = "/opt/edge/nav2_readonly_planner.yaml"

    env = dict(os.environ)
    env["PYTHONPATH"] = "/opt/edge" + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("ROS_DOMAIN_ID", "97")

    log_dir = Path(tempfile.mkdtemp(prefix="sdd097_nav2_logs_"))

    def _spawn(name: str, cmd: list[str]) -> subprocess.Popen:
        lf = log_dir / f"{name}.log"
        fh = lf.open("w", encoding="utf-8")
        p = subprocess.Popen(cmd, env=env, stdout=fh, stderr=subprocess.STDOUT, text=True)
        procs.append((name, p, lf))
        return p

    finish_monitor = None
    try:
        _spawn("tf_static", ["ros2", "run", "tf2_ros", "static_transform_publisher",
                "--x", "0", "--y", "0", "--z", "0", "--yaw", "0", "--pitch", "0", "--roll", "0",
                "--frame-id", "map", "--child-frame-id", "base_link"])
        _spawn("planner_server", ["ros2", "run", "nav2_planner", "planner_server", "--ros-args", "--params-file", config_file])
        time.sleep(1.5)
        _spawn("lifecycle_manager", ["ros2", "run", "nav2_lifecycle_manager", "lifecycle_manager",
                "--ros-args", "-r", "__node:=lifecycle_manager_planner", "--params-file", config_file])
        _spawn("readonly_bridge", [sys.executable, "-m", "ros_adapter.nav2_readonly_bridge", "--bind", "127.0.0.1", "--port", "8142"])

        bridge_url = "http://127.0.0.1:8142"
        try:
            bridge_health = _wait_bridge_ready(bridge_url, timeout_s=35.0)
        except Exception:
            for name, p, lf in procs:
                print(f"=== {name} (rc={p.poll()}) ===", file=sys.stderr)
                if lf.exists():
                    print(lf.read_text("utf-8", errors="replace")[-1500:], file=sys.stderr)
            raise
        finish_monitor = _start_ros_zero_motion_monitor()
        time.sleep(0.4)

        # 2. Run 6 positive paired scenarios: ROAM vs Real Nav2 NavfnPlanner (and SmacPlanner2D)
        scenarios = _build_paired_scenarios()
        paired_results: list[dict[str, Any]] = []
        footprint_r = 0.28
        margin_m = 0.08
        timeout_s = 5.0

        def _exec_backend(sc: dict[str, Any], backend: str, planner_id: str | None) -> dict[str, Any]:
            ref = {
                "id": sc["map_id"],
                "revision": sc["map_revision"],
                "frame": sc["published_grid"]["frame"],
                "digest": canonical_map_digest(
                    sc["published_grid"],
                    avoid=sc["avoid"],
                    semantic_layers=sc["semantic_layers"],
                    map_id=sc["map_id"],
                    map_revision=sc["map_revision"],
                ),
            }
            req: dict[str, Any] = {
                "published_grid": sc["published_grid"],
                "live_grid": sc["live_grid"],
                "pose": sc["start_pose"][:2],
                "goal": sc["goal_pose"][:2],
                "start_pose": sc["start_pose"],
                "goal_pose": sc["goal_pose"],
                "bounds": sc["bounds"],
                "footprint_radius": footprint_r,
                "clearance_margin_m": margin_m,
                "max_step": 0.80,
                "avoid": sc["avoid"],
                "execution_mode": "continuous_path",
                "observed_prefix": sc["observed_prefix"],
                "rejected": [],
                "map_ref": ref,
                "localization": _fresh_loc(frame=sc["published_grid"]["frame"]),
                "vehicle_profile": "lingao_wheeled",
                "planner_backend": backend,
                "allow_roam_fallback": False,
                "timeout_s": timeout_s,
                "correlation_id": f"sdd097-{sc['id']}-{backend}",
            }
            if sc.get("semantic_layers") is not None:
                req["semantic_layers"] = sc["semantic_layers"]
                req["stamp_ns"] = sc["stamp_ns"]
            if planner_id:
                req["planner_id"] = planner_id
            if backend == "nav2":
                req["nav2_planner_url"] = bridge_url

            # Cold-start sample (first call after map/costmap switch)
            t0 = time.perf_counter()
            cold_res = route(req)
            cold_ms = round((time.perf_counter() - t0) * 1000.0, 3)

            # Steady-state samples (map already latched in Nav2 costmap)
            steady_ms: list[float] = []
            timeouts = 0
            if cold_res.get("reason") == "planner.backend_timeout":
                timeouts += 1
            for k in range(steady_runs):
                req_k = {**req, "correlation_id": f"sdd097-{sc['id']}-{backend}-s{k}"}
                ts = time.perf_counter()
                rk = route(req_k)
                steady_ms.append(round((time.perf_counter() - ts) * 1000.0, 3))
                if rk.get("reason") == "planner.backend_timeout":
                    timeouts += 1

            receipt = cold_res.get("planner_receipt") or {}
            val = receipt.get("validation") or {}
            global_pts = cold_res.get("global_path") or cold_res.get("path") or []
            prefix_pts = cold_res.get("through_points") or cold_res.get("path") or []
            plan_ok = cold_res.get("state") in ("WAYPOINT", "COMPLETE")
            admitted = bool(plan_ok and (val.get("admitted") is True or cold_res.get("state") == "COMPLETE"))
            loaded_digest = (receipt.get("map_ref") or {}).get("loaded_map_digest")
            return {
                "backend": backend,
                "planner_id": receipt.get("planner_id") or planner_id or "roam_astar",
                "state": cold_res.get("state"),
                "reason": cold_res.get("reason"),
                "plan_succeeded": plan_ok,
                "admitted": admitted,
                "global_path_length_m": _polyline_len(global_pts) if plan_ok else None,
                "admitted_prefix_length_m": _polyline_len(prefix_pts) if (plan_ok and sc["observed_prefix"]) else None,
                "min_clearance_m": val.get("min_clearance_m"),
                "goal_error_m": val.get("goal_error_m"),
                "kinematically_feasible": val.get("kinematically_feasible"),
                "reject_codes": val.get("reject_codes") or ([] if admitted else [cold_res.get("reason")]),
                "loaded_map_digest_verified": (loaded_digest == ref["digest"]) if backend == "nav2" and plan_ok else None,
                "cold_start_ms": cold_ms,
                "steady_p50_ms": _percentile(steady_ms, 50),
                "steady_p95_ms": _percentile(steady_ms, 95),
                "steady_samples": len(steady_ms),
                "timeouts": timeouts,
            }

        for sc in scenarios:
            map_digest = canonical_map_digest(
                sc["published_grid"],
                avoid=sc["avoid"],
                semantic_layers=sc["semantic_layers"],
                map_id=sc["map_id"],
                map_revision=sc["map_revision"],
            )
            roam_r = _exec_backend(sc, "roam", None)
            nav2_navfn_r = _exec_backend(sc, "nav2", "NavfnPlanner")
            nav2_smac2d_r = _exec_backend(sc, "nav2", "SmacPlanner2D")
            paired_results.append({
                "scenario_id": sc["id"],
                "description": sc["description"],
                "expected_reachable": sc["expected_reachable"],
                "observed_prefix_mode": sc["observed_prefix"],
                "map_id": sc["map_id"],
                "map_revision": sc["map_revision"],
                "map_digest": map_digest,
                "start_pose": sc["start_pose"],
                "goal_pose": sc["goal_pose"],
                "roam": roam_r,
                "nav2_navfn": nav2_navfn_r,
                "nav2_smac2d": nav2_smac2d_r,
            })

        # 3. Run 5 negative counterexamples
        g_neg = _make_grid(40, 30, res=0.2)
        neg_ref = {
            "id": "sdd097_neg",
            "revision": "rev-neg-2",
            "frame": "map",
            "digest": canonical_map_digest(g_neg, map_id="sdd097_neg", map_revision="rev-neg-2"),
        }
        base_neg = {
            "published_grid": g_neg,
            "live_grid": g_neg,
            "pose": [1.4, 3.0],
            "goal": [6.4, 3.0],
            "start_pose": [1.4, 3.0, 0.0],
            "goal_pose": [6.4, 3.0, 0.0],
            "bounds": [0.0, 0.0, 8.0, 6.0],
            "footprint_radius": footprint_r,
            "clearance_margin_m": margin_m,
            "max_step": 0.80,
            "avoid": [],
            "execution_mode": "continuous_path",
            "rejected": [],
            "map_ref": neg_ref,
            "localization": _fresh_loc(),
            "vehicle_profile": "lingao_wheeled",
            "nav2_planner_url": bridge_url,
            "timeout_s": 3.0,
        }

        neg_cases: list[dict[str, Any]] = []
        # N1: stale map revision
        n1_roam = route({**base_neg, "planner_backend": "roam", "expected_map_revision": "rev-neg-1", "allow_roam_fallback": True})
        n1_nav2 = route({**base_neg, "planner_backend": "nav2", "expected_map_revision": "rev-neg-1", "allow_roam_fallback": True})
        neg_cases.append({
            "case_id": "stale_map_revision",
            "roam_state": n1_roam["state"], "roam_reason": n1_roam["reason"],
            "nav2_state": n1_nav2["state"], "nav2_reason": n1_nav2["reason"],
            "nav2_fallback_used": (n1_nav2.get("planner_receipt") or {}).get("fallback_used"),
            "passed": n1_roam["reason"] == "planner.map_revision_mismatch" and n1_nav2["reason"] == "planner.map_revision_mismatch",
        })
        # N2: stale localization
        stale_loc = {**_fresh_loc(), "fresh": False}
        n2_roam = route({**base_neg, "planner_backend": "roam", "localization": stale_loc, "allow_roam_fallback": True})
        n2_nav2 = route({**base_neg, "planner_backend": "nav2", "localization": stale_loc, "allow_roam_fallback": True})
        neg_cases.append({
            "case_id": "stale_localization",
            "roam_state": n2_roam["state"], "roam_reason": n2_roam["reason"],
            "nav2_state": n2_nav2["state"], "nav2_reason": n2_nav2["reason"],
            "nav2_fallback_used": (n2_nav2.get("planner_receipt") or {}).get("fallback_used"),
            "passed": n2_roam["reason"] == "planner.localization_stale" and n2_nav2["reason"] == "planner.localization_stale",
        })
        # N3: wrong frame
        wrong_loc = _fresh_loc(frame="odom")
        n3_roam = route({**base_neg, "planner_backend": "roam", "localization": wrong_loc, "allow_roam_fallback": True})
        n3_nav2 = route({**base_neg, "planner_backend": "nav2", "localization": wrong_loc, "allow_roam_fallback": True})
        neg_cases.append({
            "case_id": "wrong_frame",
            "roam_state": n3_roam["state"], "roam_reason": n3_roam["reason"],
            "nav2_state": n3_nav2["state"], "nav2_reason": n3_nav2["reason"],
            "passed": n3_roam["reason"] == "planner.frame_mismatch" and n3_nav2["reason"] == "planner.frame_mismatch",
        })
        # N4: Nav2 offline / unreachable + controlled ROAM fallback (pre-motion only)
        dead_url = "http://127.0.0.1:18142"
        n4_no_fb = route({**base_neg, "planner_backend": "nav2", "nav2_planner_url": dead_url, "allow_roam_fallback": False, "motion_started": False})
        n4_fb = route({**base_neg, "planner_backend": "nav2", "nav2_planner_url": dead_url, "allow_roam_fallback": True, "motion_started": False})
        n4_inflight = route({**base_neg, "planner_backend": "nav2", "nav2_planner_url": dead_url, "allow_roam_fallback": True, "motion_started": True})
        neg_cases.append({
            "case_id": "nav2_offline_and_controlled_fallback",
            "no_fallback_state": n4_no_fb["state"], "no_fallback_reason": n4_no_fb["reason"],
            "pre_motion_fallback_state": n4_fb["state"],
            "pre_motion_fallback_used": (n4_fb.get("planner_receipt") or {}).get("fallback_used"),
            "pre_motion_backend_error": (n4_fb.get("planner_receipt") or {}).get("backend_error_code"),
            "in_flight_state": n4_inflight["state"],
            "in_flight_fallback_used": (n4_inflight.get("planner_receipt") or {}).get("fallback_used"),
            "passed": (
                n4_no_fb["state"] == "PARTIAL"
                and n4_no_fb["reason"] == "planner.backend_unavailable"
                and n4_fb["state"] == "WAYPOINT"
                and (n4_fb.get("planner_receipt") or {}).get("fallback_used") is True
                and (n4_fb.get("planner_receipt") or {}).get("backend_error_code") == "planner.backend_unavailable"
                and n4_inflight["state"] == "PARTIAL"
                and (n4_inflight.get("planner_receipt") or {}).get("fallback_used") is False
            ),
        })
        # N5: Rogue Nav2 candidate crossing keepout zone
        def _rogue_keepout(payload):
            return {
                "ok": True,
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": "nav2-rogue-fixture",
                "frame": "map",
                "loaded_map_digest": payload["costmap_2d"]["map_digest"],
                "loaded_costmap_digest": payload["costmap_2d"]["costmap_digest"],
                "native_poses": [[1.4 + 0.25 * i, 3.0, 0.0] for i in range(21)],
            }
        n5 = route({
            **base_neg,
            "avoid": [{"center": [4.0, 3.0], "radius": 0.7}],
            "planner_backend": "nav2",
            "allow_roam_fallback": False,
            "_nav2_client": _rogue_keepout,
        })
        neg_cases.append({
            "case_id": "nav2_keepout_violation_candidate",
            "state": n5["state"],
            "reason": n5["reason"],
            "native_pose_count_retained": len((n5.get("planner_receipt") or {}).get("native_poses") or []),
            "passed": n5["state"] == "PARTIAL" and n5["reason"] == "path.keepout_violation"
            and len((n5.get("planner_receipt") or {}).get("native_poses") or []) == 21,
        })

        # 4. Second Chassis (Ackermann UGV) Heterogeneous Benchmark with REAL Nav2 SmacPlannerHybrid + Survey.preview
        ack_results: dict[str, Any] = {}

        # Group A: Same NL task / same semantic entity / same published map -> switch profile only
        ga_grid = _make_grid(60, 50, res=0.2)  # 12m x 10m
        ga_ref = {
            "id": "campus_hetero_a",
            "revision": "rev-ha-1",
            "frame": "map",
            "digest": canonical_map_digest(ga_grid, map_id="campus_hetero_a", map_revision="rev-ha-1"),
        }
        ga_start = [1.6, 2.0, 0.0]
        ga_goal = [8.2, 6.8, math.pi / 2.0]
        ga_sem = [{
            "entity_id": "ent-east-bay-01",
            "name": "东门泊位",
            "state": "confirmed",
            "anchor": [8.6, 7.0],
            "entrance_pose": list(ga_goal),
            "aliases": ["东门停车位"],
        }]
        ga_pub = {"status": "ok", "map_ref": ga_ref, "grid": ga_grid, "semantic": ga_sem, "avoid": [], "manifest": {"bounds": [0.0, 0.0, 12.0, 10.0]}}

        class _StubRoverA:
            def snapshot(self):
                return {
                    "pose": {"x": ga_start[0], "y": ga_start[1], "yaw": ga_start[2], "frame": "map"},
                    "pose_stamp_ns": 10_000_000_000,
                    "ros_now_ns": 10_050_000_000,
                    "stamp": 10_000_000_000,
                    "grid": ga_grid,
                }

        def _survey_svc_a(row, svc_name, payload):
            if svc_name == "map.load":
                row["bindings"][svc_name] = {"service": svc_name, "version": "1.0"}
                return ga_pub
            if svc_name == "map.semantic_resolve":
                row["bindings"][svc_name] = {"service": svc_name, "version": "1.0"}
                return {**ga_sem[0], "state": "resolved"}
            if svc_name == "planning.survey_route":
                row["bindings"][svc_name] = {"service": svc_name, "version": "1.8.0"}
                p = {**payload, "nav2_planner_url": bridge_url}
                return route(p)
            raise AssertionError(svc_name)

        with tempfile.TemporaryDirectory() as tmpdir:
            sv = Survey(
                rover=_StubRoverA(),
                config={"radius": 0.28, "clearance_margin_m": 0.08, "max_step": 0.80, "execution_mode": "continuous_path"},
                state=Path(tmpdir) / "sv.json",
                directory=Path(tmpdir),
                agent="http://127.0.0.1:1",
            )
            sv.service = _survey_svc_a
            sv.rows["@map/campus_hetero_a/rev-ha-1"] = {
                "kind": "map_import", "status": "SUCCEEDED", "promoted_navigation_map": True,
                "map_ref": ga_ref, "area": [0.0, 0.0, 12.0, 10.0], "markers": [], "coverage": {"ratio": 1.0},
            }
            pv_lingao_roam = sv.preview({"operation_id": "op-ha-lingao-roam", "version": "1.1", "arguments": {"place": "东门泊位"}, "vehicle_profile": "lingao_wheeled", "planner_backend": "roam"})
            pv_ack_roam = sv.preview({"operation_id": "op-ha-ack-roam", "version": "1.1", "arguments": {"place": "东门泊位"}, "vehicle_profile": "ackermann_wheeled", "planner_backend": "roam"})
            pv_ack_nav2 = sv.preview({"operation_id": "op-ha-ack-nav2", "version": "1.1", "arguments": {"place": "东门泊位"}, "vehicle_profile": "ackermann_wheeled", "planner_backend": "nav2", "planner_id": "SmacPlannerHybrid", "allow_roam_fallback": False})
            pv_ack_navfn_reject = sv.preview({"operation_id": "op-ha-ack-navfn", "version": "1.1", "arguments": {"place": "东门泊位"}, "vehicle_profile": "ackermann_wheeled", "planner_backend": "nav2", "planner_id": "NavfnPlanner", "allow_roam_fallback": False})

        sim_ack_roam = simulate_ackermann_bicycle(
            pv_ack_roam["evidence"].get("native_poses") or [],
            published_grid=ga_grid, live_grid=ga_grid, bounds=[0.0, 0.0, 12.0, 10.0],
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["ackermann_wheeled"],
            start_pose=ga_start, goal_pose=ga_goal,
        )
        sim_ack_nav2 = simulate_ackermann_bicycle(
            pv_ack_nav2["evidence"].get("native_poses") or [],
            published_grid=ga_grid, live_grid=ga_grid, bounds=[0.0, 0.0, 12.0, 10.0],
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["ackermann_wheeled"],
            start_pose=ga_start, goal_pose=ga_goal,
        )
        ack_results["group_a_both_reachable"] = {
            "nl_place_query": "东门泊位",
            "entity_id": ga_sem[0]["entity_id"],
            "map_ref": ga_ref,
            "lingao_roam": {
                "state": pv_lingao_roam["state"],
                "motion_dispatched": pv_lingao_roam["evidence"]["motion_dispatched"],
                "length_m": pv_lingao_roam["evidence"]["planned_length_m"],
            },
            "ackermann_roam_se2": {
                "state": pv_ack_roam["state"],
                "motion_dispatched": pv_ack_roam["evidence"]["motion_dispatched"],
                "validation": (pv_ack_roam["evidence"].get("planner_receipt") or {}).get("validation"),
                "bicycle_sim": {k: v for k, v in sim_ack_roam.items() if k != "trajectory"},
            },
            "ackermann_nav2_smac_hybrid": {
                "state": pv_ack_nav2["state"],
                "motion_dispatched": pv_ack_nav2["evidence"]["motion_dispatched"],
                "planner_id": (pv_ack_nav2["evidence"].get("planner_receipt") or {}).get("planner_id"),
                "loaded_map_digest_verified": (
                    ((pv_ack_nav2["evidence"].get("planner_receipt") or {}).get("map_ref") or {}).get("loaded_map_digest") == ga_ref["digest"]
                ),
                "validation": (pv_ack_nav2["evidence"].get("planner_receipt") or {}).get("validation"),
                "bicycle_sim": {k: v for k, v in sim_ack_nav2.items() if k != "trajectory"},
            },
            "ackermann_navfn_capability_rejection": {
                "state": pv_ack_navfn_reject["state"],
                "error_code": (pv_ack_navfn_reject["evidence"].get("planner_receipt") or {}).get("backend_error_code"),
                "rejected_as_expected": (
                    pv_ack_navfn_reject["state"] == "BLOCKED"
                    and (pv_ack_navfn_reject["evidence"].get("planner_receipt") or {}).get("backend_error_code") == "planner.kinematics_unsupported"
                ),
            },
        }

        # Group B1: Tight 90-degree lower corner shortcut vs wide upper compliant bypass
        # Lower passage has a crisp 1.1m-wide 90-deg corner dogleg: LingAo (differential, rotates in
        # place, r=0.28m) threads it directly (~13m); Ackermann (R_min=1.15m, r=0.36m, no in-place
        # rotation) cannot turn inside the 1.1m corner and MUST take the wide upper bypass (~17-19m).
        gb1 = _make_grid(75, 55, res=0.2)  # 15m x 11m
        _fill_rect(gb1, 0.0, 0.0, 15.0, 0.4, 100)
        _fill_rect(gb1, 0.0, 10.6, 15.0, 11.0, 100)
        _fill_rect(gb1, 0.0, 0.0, 0.4, 11.0, 100)
        _fill_rect(gb1, 14.6, 0.0, 15.0, 11.0, 100)
        # Central block y=[3.0..6.2], x=[5.0..9.6]
        _fill_rect(gb1, 5.0, 3.0, 9.6, 6.2, 100)
        # Lower tight 90-degree dogleg under the central block (y=[0.4..3.0]):
        # 1.2m horizontal slots + 1.4m vertical chute -> LingAo (r=0.28m, in-place turn) passes in ~11.6m;
        # Ackermann (R_min=1.15m, no in-place turn) cannot make two 90-deg turns inside 1.4m and detours over y>=6.2 (~18m).
        _fill_rect(gb1, 5.0, 0.4, 6.0, 1.6, 100)
        _fill_rect(gb1, 7.4, 1.8, 9.6, 3.0, 100)
        gb1_start = [2.0, 2.3, 0.0]
        gb1_goal = [12.4, 2.3, 0.0]
        gb1_ref = {"id": "campus_hetero_b1", "revision": "rev-hb1-1", "frame": "map", "digest": canonical_map_digest(gb1, map_id="campus_hetero_b1", map_revision="rev-hb1-1")}
        gb1_req = {
            "published_grid": gb1, "live_grid": gb1, "pose": gb1_start[:2], "goal": gb1_goal[:2],
            "start_pose": gb1_start, "goal_pose": gb1_goal, "bounds": [0.0, 0.0, 15.0, 11.0],
            "footprint_radius": 0.28, "clearance_margin_m": 0.08, "max_step": 0.80,
            "avoid": [], "execution_mode": "continuous_path", "rejected": [],
            "map_ref": gb1_ref, "localization": _fresh_loc(), "nav2_planner_url": bridge_url, "allow_roam_fallback": False,
        }
        b1_lingao = route({**gb1_req, "vehicle_profile": "lingao_wheeled", "planner_backend": "roam"})
        b1_ack_roam = route({**gb1_req, "vehicle_profile": "ackermann_wheeled", "planner_backend": "roam"})
        b1_ack_nav2 = route({**gb1_req, "vehicle_profile": "ackermann_wheeled", "planner_backend": "nav2", "planner_id": "SmacPlannerHybrid"})
        sim_b1_nav2 = simulate_ackermann_bicycle(
            b1_ack_nav2.get("native_poses") or [],
            published_grid=gb1, live_grid=gb1, bounds=[0.0, 0.0, 15.0, 11.0],
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["ackermann_wheeled"],
            start_pose=gb1_start, goal_pose=gb1_goal,
        )
        sim_b1_roam = simulate_ackermann_bicycle(
            b1_ack_roam.get("native_poses") or [],
            published_grid=gb1, live_grid=gb1, bounds=[0.0, 0.0, 15.0, 11.0],
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["ackermann_wheeled"],
            start_pose=gb1_start, goal_pose=gb1_goal,
        )
        ack_results["group_b1_tight_corner_detour"] = {
            "map_ref": gb1_ref,
            "lingao_roam": {"state": b1_lingao["state"], "length_m": _polyline_len(b1_lingao.get("through_points"))},
            "ackermann_roam_se2": {
                "state": b1_ack_roam["state"],
                "validation": (b1_ack_roam.get("planner_receipt") or {}).get("validation"),
                "bicycle_sim": {k: v for k, v in sim_b1_roam.items() if k != "trajectory"},
            },
            "ackermann_nav2_smac_hybrid": {
                "state": b1_ack_nav2["state"],
                "validation": (b1_ack_nav2.get("planner_receipt") or {}).get("validation"),
                "bicycle_sim": {k: v for k, v in sim_b1_nav2.items() if k != "trajectory"},
            },
        }

        # Group B2: Tight 1.0m 90-deg L-corridor with NO wide bypass -> LingAo passes, Ackermann MUST report unreachable
        gb2 = _make_grid(45, 45, res=0.2, fill=100)
        _fill_rect(gb2, 0.8, 1.4, 5.0, 2.4, 0)
        _fill_rect(gb2, 4.0, 1.4, 5.0, 7.6, 0)
        gb2_start = [1.4, 1.9, 0.0]
        gb2_goal = [4.5, 6.8, math.pi / 2.0]
        gb2_ref = {"id": "campus_hetero_b2", "revision": "rev-hb2-1", "frame": "map", "digest": canonical_map_digest(gb2, map_id="campus_hetero_b2", map_revision="rev-hb2-1")}
        gb2_req = {
            "published_grid": gb2, "live_grid": gb2, "pose": gb2_start[:2], "goal": gb2_goal[:2],
            "start_pose": gb2_start, "goal_pose": gb2_goal, "bounds": [0.0, 0.0, 9.0, 9.0],
            "footprint_radius": 0.28, "clearance_margin_m": 0.08, "max_step": 0.80,
            "avoid": [], "execution_mode": "continuous_path", "rejected": [],
            "map_ref": gb2_ref, "localization": _fresh_loc(), "nav2_planner_url": bridge_url, "allow_roam_fallback": False,
        }
        b2_lingao = route({**gb2_req, "vehicle_profile": "lingao_wheeled", "planner_backend": "roam"})
        b2_ack_roam = route({**gb2_req, "vehicle_profile": "ackermann_wheeled", "planner_backend": "roam"})
        b2_ack_nav2 = route({**gb2_req, "vehicle_profile": "ackermann_wheeled", "planner_backend": "nav2", "planner_id": "SmacPlannerHybrid"})
        ack_results["group_b2_tight_corner_unreachable"] = {
            "map_ref": gb2_ref,
            "lingao_roam": {"state": b2_lingao["state"], "length_m": _polyline_len(b2_lingao.get("through_points"))},
            "ackermann_roam_se2": {"state": b2_ack_roam["state"], "reason": b2_ack_roam.get("reason")},
            "ackermann_nav2_smac_hybrid": {"state": b2_ack_nav2["state"], "reason": b2_ack_nav2.get("reason")},
            "passed": (
                b2_lingao["state"] == "WAYPOINT"
                and b2_ack_roam["state"] == "PARTIAL"
                and b2_ack_nav2["state"] == "PARTIAL"
            ),
        }

        readonly_proof = finish_monitor()
        finish_monitor = None

        # Aggregate pass/fail criteria
        paired_all_pass = True
        for row in paired_results:
            exp = row["expected_reachable"]
            for key in ("roam", "nav2_navfn", "nav2_smac2d"):
                entry = row[key]
                if exp:
                    if not (entry["plan_succeeded"] and entry["admitted"]):
                        paired_all_pass = False
                    if key.startswith("nav2_") and not entry["loaded_map_digest_verified"]:
                        paired_all_pass = False
                    if row["observed_prefix_mode"]:
                        if entry["admitted_prefix_length_m"] is None or entry["global_path_length_m"] is None:
                            paired_all_pass = False
                        elif entry["admitted_prefix_length_m"] >= entry["global_path_length_m"]:
                            paired_all_pass = False
                else:
                    if entry["plan_succeeded"] or entry["admitted"]:
                        paired_all_pass = False

        neg_all_pass = all(c["passed"] for c in neg_cases)
        ga_ok = (
            ack_results["group_a_both_reachable"]["lingao_roam"]["state"] == "SUCCEEDED"
            and ack_results["group_a_both_reachable"]["ackermann_roam_se2"]["state"] == "SUCCEEDED"
            and ack_results["group_a_both_reachable"]["ackermann_roam_se2"]["bicycle_sim"]["reached"]
            and ack_results["group_a_both_reachable"]["ackermann_nav2_smac_hybrid"]["state"] == "SUCCEEDED"
            and ack_results["group_a_both_reachable"]["ackermann_nav2_smac_hybrid"]["loaded_map_digest_verified"]
            and ack_results["group_a_both_reachable"]["ackermann_nav2_smac_hybrid"]["bicycle_sim"]["reached"]
            and ack_results["group_a_both_reachable"]["ackermann_navfn_capability_rejection"]["rejected_as_expected"]
        )
        gb1_ok = (
            ack_results["group_b1_tight_corner_detour"]["lingao_roam"]["state"] == "WAYPOINT"
            and ack_results["group_b1_tight_corner_detour"]["ackermann_roam_se2"]["state"] == "WAYPOINT"
            and ack_results["group_b1_tight_corner_detour"]["ackermann_roam_se2"]["bicycle_sim"]["reached"]
            and ack_results["group_b1_tight_corner_detour"]["ackermann_nav2_smac_hybrid"]["state"] == "WAYPOINT"
            and ack_results["group_b1_tight_corner_detour"]["ackermann_nav2_smac_hybrid"]["bicycle_sim"]["reached"]
        )
        gb2_ok = ack_results["group_b2_tight_corner_unreachable"]["passed"]
        ack_all_pass = ga_ok and gb1_ok and gb2_ok
        overall_pass = bool(paired_all_pass and neg_all_pass and ack_all_pass and readonly_proof["strict_readonly_verified"])

        report = {
            "schema_version": 1,
            "sdd": "SDD-097",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "verification_scope": "host_docker_x86_64_real_ros2_nav2_simulation",
            "hardware_signed_off": False,
            "environment": {
                "git_revision": git_sha,
                "docker_image": image_tag,
                "ros_distro": os.environ.get("ROS_DISTRO", "jazzy"),
                "nav2_planner_pkg_version": _dpkg_version(f"ros-{os.environ.get('ROS_DISTRO', 'jazzy')}-nav2-planner"),
                "nav2_smac_planner_pkg_version": _dpkg_version(f"ros-{os.environ.get('ROS_DISTRO', 'jazzy')}-nav2-smac-planner"),
                "bridge_health": bridge_health,
                "machine": platform.machine(),
                "python_version": platform.python_version(),
                "steady_samples_per_case": steady_runs,
            },
            "readonly_motion_counter_proof": readonly_proof,
            "paired_positive_scenarios": paired_results,
            "negative_counterexamples": neg_cases,
            "ackermann_heterogeneous_validation": ack_results,
            "summary": {
                "overall_passed": overall_pass,
                "paired_positive_passed": paired_all_pass,
                "negative_counterexamples_passed": neg_all_pass,
                "ackermann_heterogeneous_passed": ack_all_pass,
                "strict_readonly_motion_zero": readonly_proof["strict_readonly_verified"],
                "group_a_passed": ga_ok,
                "group_b1_passed": gb1_ok,
                "group_b2_passed": gb2_ok,
            },
        }
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        return 0 if overall_pass else 1
    finally:
        if finish_monitor is not None:
            try:
                finish_monitor()
            except Exception:
                pass
        for _name, p, _lf in reversed(procs):
            try:
                p.send_signal(signal.SIGTERM)
            except Exception:
                pass
        for _name, p, _lf in reversed(procs):
            try:
                p.wait(timeout=4)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="SDD-097 paired ROAM vs real Nav2 read-only acceptance")
    parser.add_argument("--image", default="edge-agent-ros/nav2-planner:jazzy")
    parser.add_argument("--output", default=str(ROOT / "artifacts/verification/sdd097-nav2-roam-20261209/paired-benchmark.json"))
    parser.add_argument("--steady-runs", type=int, default=5)
    parser.add_argument("--in-container", action="store_true")
    parser.add_argument("--git-sha", default="")
    args = parser.parse_args()

    out_path = Path(args.output).resolve()
    if args.in_container:
        return _run_in_container(out_path, args.steady_runs, args.git_sha or "unknown", args.image)

    try:
        git_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        git_sha = "unknown"
    try:
        image_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", args.image], text=True).strip()
    except Exception:
        image_id = args.image

    out_path.parent.mkdir(parents=True, exist_ok=True)
    container_out = f"/evidence/{out_path.name}"
    cmd = [
        "docker", "run", "--rm",
        "-v", f"{ROOT}:/opt/edge:ro",
        "-v", f"{out_path.parent}:/evidence",
        "-e", "ROS_DOMAIN_ID=97",
        "-e", "RMW_IMPLEMENTATION=rmw_cyclonedds_cpp",
        args.image,
        "/bin/bash", "-lc",
        f"source /opt/ros/$ROS_DISTRO/setup.bash && python3 -B /opt/edge/tests/system/nav2_roam_paired_acceptance.py "
        f"--in-container --output {container_out} --steady-runs {args.steady_runs} "
        f"--image '{args.image} ({image_id[:19]})' --git-sha '{git_sha}'",
    ]
    res = subprocess.run(cmd)
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
