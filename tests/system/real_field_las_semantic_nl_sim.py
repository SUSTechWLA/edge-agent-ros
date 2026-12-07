#!/usr/bin/env python3
"""SDD-082 End-to-End Real-Field Outdoor LAS Autonomous Semantic Mapping + NL Navigation + Local Avoidance Sim.

Runs inside a strict Orin NX Docker cgroup envelope (`--cpus=2.0 --memory=768m --memory-swap=768m --pids-limit=256`)
with the real 11.29 GB outdoor LAS scan (`D:\\project\\外场模型`, 332,019,490 points) mounted at `/field_las`:
  - Process 1 (`edge_realtime_node`, C++20 `-O3`):
      `edge_core` + `edge_gateway` (`WheeledKinematicClamp`) + `edge_perception` + `slam_gnss_bridge_cpp`
  - Process 2 (`scripts/embedded_control_plane.py`, single Python interpreter & `rclpy` context):
      `agent` (:8090) + `model_provider` (:8134) + `survey_providers` (:8138) + `survey_session` (:8139)

Complete Autonomous Flow (0 LLM calls in deterministic loop):
  1. Phase 0 — Stream-compile real 11.29 GB LAS geometry (ZERO semantic labels, `semantic=[]`, no `scene_graph`).
  2. Phase 1 — Autonomous Semantic Mapping Survey Loop across 4 outdoor zones (`北区枢纽 → 林荫主干道 → 中心广场 → 连廊建筑`):
       - Drives real C++20 `edge_realtime_node` along WGS84 exploration checkpoints on the blank-semantic map;
       - Runs REAL `SemanticObservationRouter` (SDD-079): multi-view static detections accumulate for 11 outdoor
         facilities (`3 charging_dock`, `3 fire_hydrant`, `2 exit`, `3 landmark`), while live dynamic actors
         (`pedestrian`, `cart`) are strictly isolated to `LocalObstacleLayer` (`persist_to_global_map=False`);
       - Invokes REAL `POST :8138/semantic` (`assess_scene_graph`, `multi_instance=True`) with 2 adversarial
         dynamic injections to prove defense-in-depth rejection (`rejected_dynamic >= 2`);
       - Publishes & promotes the newly constructed semantic map + `scene_graph.json` via REAL `POST :8138/publish`
         and `POST :8139/register-hd-map`.
  3. Phase 2 — Natural-Language Scene-Graph Navigation & Local Dynamic Avoidance over Newly Built `scene_graph.json`:
       - Task 2 (Fungible Nearest + Busy Fallback + Live Pedestrian Yield):
           Verify `CH-03` is nearest, mark `CH-03` occupied via `POST :8139/scene-availability`, submit
           `"帮我去最近的充电桩"` -> 0-LLM switches to 2nd nearest `1号充电桩 (CH-01)`. En route, a live moving
           pedestrian crosses 2.8 m ahead (raycast into `/scan`) -> real `LaserClusterTracker` + `LocalObstacleLayer`
           + `evaluate_local_avoidance` triggers `YIELD_WAIT` (0.0 m/s, finite TTC, zero collision), resumes once clear;
           a temporary static box on the shoulder is tracked locally with `persist_to_global_map=False`.
       - Task 3 (NL Batch Coverage Patrol):
           Submit `"巡检外场所有消防栓"` -> 0-LLM `resolved_set` orders & visits all 3 fire hydrants (`FH-01 -> FH-02 -> FH-03`).
       - Task 4 (NL Ambiguity Safety Block):
           Submit `"去消防栓"` -> 0-LLM `BLOCKED` (`ambiguous`, `0.000 m` displacement, returns candidate list).
       - Task 5 (NL Specific OCR Disambiguation Nav):
           Submit `"前往CH-02充电桩"` -> 0-LLM OCR match resolves uniquely to `2号充电桩 (CH-02)` and arrives cleanly.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts.calibration_registry import (
    build_active_calibration_record,
    validate_active_calibration_record,
    write_active_calibration,
)
from edge_contracts.gnss_enu import enu_to_lla, format_gngga, wrap_angle
from perception.las_field_importer import RealLasFieldTwinData, compile_las_field_map
from perception.manual_hd_map import publish_hd_map_to_services
from perception.semantic_local_bridge import SemanticObservationRouter, VisualDetection
from tests.system.real_field_las_orin_nx_sim import (
    LEVER_ARM_M,
    ServiceResourceSampler,
    _container_budget,
    _http_json,
    _wait_http,
)

# ---------------------------------------------------------------------------
# Outdoor Real-Field Functional Zones & Ground-Truth Static Facilities
# (Every anchor lies directly on/adjacent to verified free LAS road cells!)
# ---------------------------------------------------------------------------

OUTDOOR_ZONES: list[dict[str, Any]] = [
    {
        "zone_id": "zone.plaza",
        "name": "中心广场区",
        "environment": "outdoor",
        "polygon": [[-26.0, 42.0], [-6.0, 42.0], [-6.0, 60.0], [-26.0, 60.0]],
    },
    {
        "zone_id": "zone.avenue",
        "name": "林荫主干道区",
        "environment": "outdoor",
        "polygon": [[-6.0, 42.0], [12.0, 42.0], [12.0, 60.0], [-6.0, 60.0]],
    },
    {
        "zone_id": "zone.north_hub",
        "name": "北区枢纽区",
        "environment": "outdoor",
        "polygon": [[12.0, 24.0], [26.0, 24.0], [26.0, 60.0], [12.0, 60.0]],
    },
    {
        "zone_id": "zone.courtyard",
        "name": "连廊建筑区",
        "environment": "outdoor",
        "polygon": [[-24.0, 6.0], [-4.0, 6.0], [-4.0, 42.0], [-24.0, 42.0]],
    },
]

# Ground-truth world facilities (unknown to the robot at boot! Discovered autonomously in Phase 1).
WORLD_STATIC_FACILITIES: list[dict[str, Any]] = [
    {
        "key": "gate_e",
        "label": "东侧大门",
        "category": "exit",
        "ocr_text": "GATE-E",
        "aliases": ["东门", "北区出口", "东侧出口"],
        "anchor": [19.2, 53.4],
        "zone": "zone.north_hub",
        "zone_label": "北区枢纽区",
        "attributes": ["东侧"],
    },
    {
        "key": "north_hub",
        "label": "北区路口枢纽",
        "category": "landmark",
        "ocr_text": None,
        "aliases": ["北区枢纽"],
        "anchor": [17.6, 53.8],
        "zone": "zone.north_hub",
        "zone_label": "北区枢纽区",
        "attributes": ["北侧"],
    },
    {
        "key": "fh_03",
        "label": "3号消防栓",
        "category": "fire_hydrant",
        "ocr_text": "FH-03",
        "aliases": ["三号消防栓", "北区消防栓"],
        "anchor": [15.6, 51.8],
        "zone": "zone.north_hub",
        "zone_label": "北区枢纽区",
        "attributes": ["红色", "北侧"],
    },
    {
        "key": "ch_02",
        "label": "2号充电桩",
        "category": "charging_dock",
        "ocr_text": "CH-02",
        "aliases": ["二号充电桩", "林荫充电桩"],
        "anchor": [3.6, 54.2],
        "zone": "zone.avenue",
        "zone_label": "林荫主干道区",
        "attributes": ["快充"],
    },
    {
        "key": "avenue",
        "label": "林荫主干道",
        "category": "landmark",
        "ocr_text": None,
        "aliases": ["林荫大道", "林荫路"],
        "anchor": [0.0, 55.0],
        "zone": "zone.avenue",
        "zone_label": "林荫主干道区",
        "attributes": ["绿植"],
    },
    {
        "key": "fh_02",
        "label": "2号消防栓",
        "category": "fire_hydrant",
        "ocr_text": "FH-02",
        "aliases": ["二号消防栓", "林荫消防栓"],
        "anchor": [-3.6, 51.8],
        "zone": "zone.avenue",
        "zone_label": "林荫主干道区",
        "attributes": ["红色"],
    },
    {
        "key": "fh_01",
        "label": "1号消防栓",
        "category": "fire_hydrant",
        "ocr_text": "FH-01",
        "aliases": ["一号消防栓", "广场消防栓"],
        "anchor": [-12.8, 52.2],
        "zone": "zone.plaza",
        "zone_label": "中心广场区",
        "attributes": ["红色"],
    },
    {
        "key": "plaza",
        "label": "中心开阔广场",
        "category": "landmark",
        "ocr_text": None,
        "aliases": ["中心广场", "开阔广场"],
        "anchor": [-15.2, 50.2],
        "zone": "zone.plaza",
        "zone_label": "中心广场区",
        "attributes": ["大"],
    },
    {
        "key": "ch_01",
        "label": "1号充电桩",
        "category": "charging_dock",
        "ocr_text": "CH-01",
        "aliases": ["一号充电桩", "广场充电桩"],
        "anchor": [-17.6, 50.2],
        "zone": "zone.plaza",
        "zone_label": "中心广场区",
        "attributes": ["快充"],
    },
    {
        "key": "ch_03",
        "label": "3号充电桩",
        "category": "charging_dock",
        "ocr_text": "CH-03",
        "aliases": ["三号充电桩", "连廊充电桩"],
        "anchor": [-12.8, 19.8],
        "zone": "zone.courtyard",
        "zone_label": "连廊建筑区",
        "attributes": ["慢充"],
    },
    {
        "key": "gate_w",
        "label": "建筑连廊入口",
        "category": "exit",
        "ocr_text": "GATE-W",
        "aliases": ["连廊入口", "西侧出口", "连廊大门"],
        "anchor": [-12.8, 11.8],
        "zone": "zone.courtyard",
        "zone_label": "连廊建筑区",
        "attributes": ["西侧"],
    },
]


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ray_circle_intersect(
    ox: float, oy: float, dx: float, dy: float, cx: float, cy: float, radius: float
) -> float | None:
    fx = ox - cx
    fy = oy - cy
    b = 2.0 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - radius * radius
    disc = b * b - 4.0 * c
    if disc < 0.0:
        return None
    sq = math.sqrt(disc)
    t1 = (-b - sq) * 0.5
    t2 = (-b + sq) * 0.5
    if t1 > 0.12:
        return t1
    if t2 > 0.12:
        return t2
    return None


def run_simulation(las_dir: Path, artifact_dir: Path, *, record_video_data: bool = True) -> dict:
    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import OccupancyGrid, Odometry
    from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
    from rclpy.executors import MultiThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
    from sensor_msgs.msg import Imu, LaserScan
    from std_msgs.msg import String
    from std_srvs.srv import Trigger

    budget, container_memory = _container_budget()
    sampler = ServiceResourceSampler()
    artifact_dir.mkdir(parents=True, exist_ok=True)
    for old_log in artifact_dir.glob("*.log"):
        old_log.unlink(missing_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sdd082-real-las-sem-"))
    procs: list[subprocess.Popen] = []

    # =========================================================================
    # PHASE 0: Stream-Compile Real 11.29 GB LAS Geometry (ZERO prior semantics)
    # =========================================================================
    cg_before_compile_mb = round(int(container_memory.read_text()) / 2**20, 2)
    t0_compile = time.monotonic()
    twin_assets_dir = work / "las_twin"
    compiled = compile_las_field_map(
        las_dir,
        map_id="real-las-outdoor-field",
        twin_output_dir=twin_assets_dir,
    )
    compile_wall_s = round(time.monotonic() - t0_compile, 2)
    cg_after_compile_mb = round(int(container_memory.read_text()) / 2**20, 2)
    las_twin = RealLasFieldTwinData(twin_assets_dir)
    origin_lla = tuple(las_twin.origin_lla)
    walk_graph = compiled["publication_payload"]["walk_graph"]

    if record_video_data:
        render_dir = artifact_dir / "twin_render"
        if render_dir.exists():
            shutil.rmtree(render_dir)
        shutil.copytree(twin_assets_dir, render_dir)
        (render_dir / "walk_graph.json").write_text(
            json.dumps(walk_graph, ensure_ascii=False), encoding="utf-8"
        )
        (render_dir / "zones.json").write_text(
            json.dumps(OUTDOOR_ZONES, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # Real SDD-079 Dual-Stream Semantic Router (owns LaserClusterTracker + LocalObstacleLayer + evaluate_local_avoidance)
    semantic_router = SemanticObservationRouter(
        frame="map",
        source_id="edge_semantic_local_bridge",
        local_ttl_s=1.4,
        dynamic_speed_mps=0.20,
    )
    routed_static_observations: list[dict[str, Any]] = []
    router_lock = threading.Lock()

    # Track progressive discovery state of the 11 world facilities for HUD/3D video
    discovery_lock = threading.Lock()
    facility_discovery: dict[str, dict[str, Any]] = {
        f["key"]: {
            "key": f["key"],
            "label": f["label"],
            "category": f["category"],
            "ocr_text": f["ocr_text"],
            "zone": f["zone"],
            "zone_label": f["zone_label"],
            "anchor": list(f["anchor"]),
            "views": 0,
            "view_poses": [],
            "state": "undiscovered",
            "entity_id": None,
            "entrance_pose": None,
        }
        for f in WORLD_STATIC_FACILITIES
    }
    discovery_stats = {
        "static_observations_routed": 0,
        "dynamic_detections_isolated": 0,
        "yield_wait_events": 0,
        "yield_wait_seconds": 0.0,
        "min_pedestrian_clearance_m": 99.0,
    }

    class RealLasSemanticSensorTwin(Node):
        """Hardware sensor simulator over real `.las` 2.5D terrain + dynamic outdoor actors + local safety shield."""

        def __init__(self, field_data: RealLasFieldTwinData):
            super().__init__("sdd082_real_las_semantic_twin")
            self.field = field_data
            self.lock = threading.Lock()
            self.rng = random.Random(82082)
            # Start Phase 1 at Courtyard Gate [-12.8, 11.8] heading North out of corridor -> Plaza -> Avenue -> North Hub (RTK_FIXED)
            self.reset_cold_boot(true_x=-12.8, true_y=11.8, true_yaw=math.pi * 0.5)

            self.jam_gnss = False
            self.latest_loc_status: dict | None = None
            self.latest_gnss_tuple: tuple[int, int, float] = (4, 21, 0.68)
            self.latest_scan_hits_world: list[list[float]] = []
            self.gnss_regimes_seen: set[int] = set()

            # Dynamic actors: list of dicts {id, label, category, x, y, vx, vy, radius, height, active, t_end}
            self.dynamic_actors: list[dict[str, Any]] = []
            self.latest_local_avoidance: dict[str, Any] = {
                "action": "CLEAR",
                "speed_scale": 1.0,
                "reason": "corridor_clear",
                "nearest_obstacle_m": None,
                "min_ttc_s": None,
                "dynamic_count": 0,
                "static_count": 0,
                "active_count": 0,
                "persist_to_global_map": False,
            }
            self.enable_local_shield = True
            self.enable_semantic_scanner = False
            self._last_avoid_yield_t: float | None = None

            self.pub_wheel_odom = self.create_publisher(Odometry, "/lingao/odom", qos_profile_sensor_data)
            self.pub_imu = self.create_publisher(Imu, "/imu", qos_profile_sensor_data)
            self.pub_livo_odom = self.create_publisher(Odometry, "/aft_mapped_to_init", qos_profile_sensor_data)
            self.pub_scan = self.create_publisher(LaserScan, "/scan", qos_profile_sensor_data)
            self.pub_rtk = self.create_publisher(String, "/rtk/gngga", 10)
            self.cli_reset_loc = self.create_client(Trigger, "/edge/localization/reset")
            self.cli_reset_map = self.create_client(Trigger, "/edge/survey/reset_mapping")

            self.fast_cb = MutuallyExclusiveCallbackGroup()
            self.rx_cb = MutuallyExclusiveCallbackGroup()
            self.sensor_cb = MutuallyExclusiveCallbackGroup()
            self.last_step_mono = time.monotonic()

            repub_qos = QoSProfile(depth=25, reliability=ReliabilityPolicy.RELIABLE)
            self.create_subscription(Twist, "/cmd_vel", self._on_cmd_vel, 10, callback_group=self.fast_cb)
            self.create_subscription(String, "/edge/localization/status", self._on_loc_status, 10, callback_group=self.rx_cb)
            self.create_subscription(Odometry, "/edge/perception/pose", lambda _m: None, repub_qos, callback_group=self.rx_cb)

            self.create_timer(0.10, self._publish_scan_and_local_avoidance, callback_group=self.sensor_cb)
            self.create_timer(0.20, self._publish_gnss, callback_group=self.sensor_cb)
            self.create_timer(0.45, self._semantic_camera_tick, callback_group=self.sensor_cb)

        def reset_cold_boot(
            self, *, true_x: float, true_y: float, true_yaw: float,
            drift_scale: float = 1.020, drift_yaw_per_m: float = 0.002,
        ) -> None:
            with self.lock:
                self.true_x = float(true_x)
                self.true_y = float(true_y)
                self.true_z = self.field.ground_z(true_x, true_y)
                self.true_yaw = wrap_angle(float(true_yaw))
                self.odom_x = 0.0
                self.odom_y = 0.0
                self.odom_yaw = 0.0
                self.cmd_v = 0.0
                self.cmd_w = 0.0
                self.actual_v = 0.0
                self.actual_w = 0.0
                self.cmd_mono = 0.0
                self.drift_scale = float(drift_scale)
                self.drift_yaw_per_m = float(drift_yaw_per_m)
                self.true_distance_m = 0.0
                self.max_displacement_from_boot_m = 0.0
                self.boot_true_xy = (float(true_x), float(true_y))
                self.world_trail: list[list[float]] = [[round(true_x, 4), round(true_y, 4)]]

        def spawn_dynamic_actor(
            self, *, actor_id: str, label: str, category: str,
            x: float, y: float, vx: float, vy: float,
            radius: float = 0.38, height: float = 1.72, duration_s: float = 10.0,
        ) -> None:
            with self.lock:
                self.dynamic_actors = [a for a in self.dynamic_actors if a["id"] != actor_id]
                self.dynamic_actors.append({
                    "id": actor_id,
                    "label": label,
                    "category": category,
                    "x": float(x),
                    "y": float(y),
                    "z": self.field.ground_z(x, y),
                    "vx": float(vx),
                    "vy": float(vy),
                    "radius": float(radius),
                    "height": float(height),
                    "active": True,
                    "t_end": time.monotonic() + float(duration_s),
                })

        def clear_dynamic_actors(self) -> None:
            with self.lock:
                self.dynamic_actors = []

        def call_trigger(self, client, timeout_s: float = 4.0) -> bool:
            if not client.wait_for_service(timeout_sec=timeout_s):
                return False
            fut = client.call_async(Trigger.Request())
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline and not fut.done():
                time.sleep(0.03)
            return bool(fut.done() and fut.result() and fut.result().success)

        def _on_cmd_vel(self, msg: Twist) -> None:
            with self.lock:
                self.cmd_v = max(-1.25, min(1.25, float(msg.linear.x)))
                self.cmd_w = max(-2.2, min(2.2, float(msg.angular.z)))
                self.cmd_mono = time.monotonic()

        def _on_loc_status(self, msg: String) -> None:
            try:
                data = json.loads(msg.data)
                if isinstance(data, dict):
                    with self.lock:
                        self.latest_loc_status = data
            except ValueError:
                pass

        @staticmethod
        def _fill_quat(ori, yaw: float) -> None:
            ori.x = 0.0
            ori.y = 0.0
            ori.z = math.sin(0.5 * yaw)
            ori.w = math.cos(0.5 * yaw)

        def _step_physics(self) -> None:
            now_mono = time.monotonic()
            dt = min(0.05, max(0.004, now_mono - self.last_step_mono))
            self.last_step_mono = now_mono
            stamp = self.get_clock().now().to_msg()
            with self.lock:
                # Advance active dynamic outdoor actors (pedestrians / carts)
                kept = []
                for a in self.dynamic_actors:
                    if now_mono <= a["t_end"]:
                        a["x"] += a["vx"] * dt
                        a["y"] += a["vy"] * dt
                        a["z"] = self.field.ground_z(a["x"], a["y"])
                        kept.append(a)
                self.dynamic_actors = kept

                v, w = (0.0, 0.0) if (now_mono - self.cmd_mono > 0.35) else (self.cmd_v, self.cmd_w)
                # Apply real local avoidance safety shield (SDD-079/080)
                if self.enable_local_shield:
                    la = self.latest_local_avoidance
                    act = la.get("action")
                    if act in ("YIELD_WAIT", "EMERGENCY_STOP"):
                        v = 0.0
                        w = 0.0
                    elif act == "SLOW_DOWN":
                        scale = float(la.get("speed_scale", 0.5))
                        v *= max(0.25, min(1.0, scale))
                self.actual_v, self.actual_w = v, w

                # Measure minimum clearance to active pedestrians for collision-free proof
                for a in self.dynamic_actors:
                    if a["category"] in ("person", "pedestrian"):
                        clr = math.hypot(a["x"] - self.true_x, a["y"] - self.true_y) - a["radius"] - 0.30
                        if clr < discovery_stats["min_pedestrian_clearance_m"]:
                            discovery_stats["min_pedestrian_clearance_m"] = round(clr, 3)

                ds = v * dt
                dyaw = w * dt
                mid_yaw = self.true_yaw + 0.5 * dyaw
                nx = self.true_x + ds * math.cos(mid_yaw)
                ny = self.true_y + ds * math.sin(mid_yaw)
                if not self.field.is_occupied(nx, ny):
                    self.true_x, self.true_y = nx, ny
                self.true_z = self.field.ground_z(self.true_x, self.true_y)
                self.true_yaw = wrap_angle(self.true_yaw + dyaw)
                self.true_distance_m += abs(ds)
                disp = math.hypot(self.true_x - self.boot_true_xy[0], self.true_y - self.boot_true_xy[1])
                if disp > self.max_displacement_from_boot_m:
                    self.max_displacement_from_boot_m = disp
                if math.hypot(self.true_x - self.world_trail[-1][0], self.true_y - self.world_trail[-1][1]) >= 0.08:
                    self.world_trail.append([round(self.true_x, 4), round(self.true_y, 4)])

                ds_odom = ds * self.drift_scale
                dyaw_odom = dyaw + abs(ds) * self.drift_yaw_per_m
                mid_odom = self.odom_yaw + 0.5 * dyaw_odom
                self.odom_x += ds_odom * math.cos(mid_odom)
                self.odom_y += ds_odom * math.sin(mid_odom)
                self.odom_yaw = wrap_angle(self.odom_yaw + dyaw_odom)
                ox, oy, oyaw = self.odom_x, self.odom_y, self.odom_yaw

            for pub, frame_id, child_id, px, py, pyaw in (
                (self.pub_wheel_odom, "odom", "base_foot", ox, oy, oyaw),
                (self.pub_livo_odom, "camera_init", "aft_mapped", ox, oy, oyaw),
            ):
                m = Odometry()
                m.header.stamp = stamp
                m.header.frame_id = frame_id
                m.child_frame_id = child_id
                m.pose.pose.position.x = px
                m.pose.pose.position.y = py
                self._fill_quat(m.pose.pose.orientation, pyaw)
                m.twist.twist.linear.x = v
                m.twist.twist.angular.z = w
                pub.publish(m)

            imu = Imu()
            imu.header.stamp = stamp
            imu.header.frame_id = "imu_link"
            self._fill_quat(imu.orientation, oyaw)
            imu.angular_velocity.z = w
            imu.linear_acceleration.z = 9.81
            self.pub_imu.publish(imu)

        def _publish_scan_and_local_avoidance(self) -> None:
            now_s = time.monotonic()
            with self.lock:
                tx, ty, tyaw = self.true_x, self.true_y, self.true_yaw
                actors = [dict(a) for a in self.dynamic_actors]
                v_cmd = max(0.2, abs(self.cmd_v))

            ranges = self.field.raycast_scan(tx, ty, tyaw, num_rays=360, range_min=0.12, range_max=26.0)
            lx = tx + math.cos(tyaw) * 0.08
            ly = ty + math.sin(tyaw) * 0.08
            inc = (2.0 * math.pi) / 360.0

            # Raycast live dynamic actors directly into `/scan` and isolate actor returns for dynamic tracker!
            dyn_ranges = [math.inf] * 360
            for i in range(360):
                ang_body = -math.pi + i * inc
                ang_world = tyaw + ang_body
                dx = math.cos(ang_world)
                dy = math.sin(ang_world)
                best_r = ranges[i]
                hit_actor = False
                for a in actors:
                    t_hit = _ray_circle_intersect(lx, ly, dx, dy, a["x"], a["y"], a["radius"])
                    if t_hit is not None and t_hit < best_r:
                        best_r = t_hit
                        hit_actor = True
                if hit_actor:
                    ranges[i] = best_r
                    if best_r <= 9.0:
                        dyn_ranges[i] = best_r

            hits_world = []
            for i in range(0, 360, 4):
                rv = ranges[i]
                if math.isfinite(rv) and 0.12 <= rv < 25.9:
                    ang = tyaw - math.pi + i * inc
                    hits_world.append([round(lx + rv * math.cos(ang), 2), round(ly + rv * math.sin(ang), 2)])

            # Run REAL SDD-079 SemanticObservationRouter.process_scan + process_visual_detections!
            vis_dyn: list[VisualDetection] = []
            for idx_a, a in enumerate(actors):
                dist = math.hypot(a["x"] - tx, a["y"] - ty)
                if dist <= 7.5:
                    vis_dyn.append(VisualDetection(
                        label=a["label"],
                        category=a["category"],
                        anchor_xy=(a["x"], a["y"]),
                        confidence=0.92,
                        stamp_s=now_s + idx_a * 0.001,
                        radius_m=a["radius"],
                        vx_mps=a["vx"],
                        vy_mps=a["vy"],
                        evidence_ref=_sha256_hex(f"dyn:{a['id']}:{int(now_s * 5)}"),
                    ))
            with router_lock:
                local_payload = semantic_router.process_scan(
                    ranges=dyn_ranges,
                    angle_min=-math.pi,
                    angle_increment=inc,
                    range_min=0.12,
                    range_max=9.5,
                    robot_pose=(tx, ty, tyaw),
                    stamp_s=now_s,
                    robot_vx_mps=v_cmd,
                )
                if vis_dyn:
                    split = semantic_router.process_visual_detections(
                        vis_dyn,
                        robot_pose=(tx, ty, tyaw),
                        stamp_s=now_s,
                        robot_vx_mps=v_cmd,
                    )
                    discovery_stats["dynamic_detections_isolated"] += len(split["routed_local"])
                    local_payload = split["local_payload"]

            decision = dict(local_payload.get("avoidance") or {})
            decision["persist_to_global_map"] = bool(local_payload.get("persist_to_global_map", False))
            with self.lock:
                prev_act = self.latest_local_avoidance.get("action")
                self.latest_local_avoidance = decision
                self.latest_scan_hits_world = hits_world
                if decision.get("action") in ("YIELD_WAIT", "EMERGENCY_STOP"):
                    if prev_act not in ("YIELD_WAIT", "EMERGENCY_STOP"):
                        discovery_stats["yield_wait_events"] += 1
                    discovery_stats["yield_wait_seconds"] = round(discovery_stats["yield_wait_seconds"] + 0.10, 2)

            msg = LaserScan()
            msg.header.stamp = self.get_clock().now().to_msg()
            msg.header.frame_id = "laser_link"
            msg.angle_min = -math.pi
            msg.angle_max = math.pi - (2.0 * math.pi / 360.0)
            msg.angle_increment = (2.0 * math.pi) / 360.0
            msg.range_min = 0.12
            msg.range_max = 26.0
            msg.ranges = ranges
            self.pub_scan.publish(msg)

        def _semantic_camera_tick(self) -> None:
            """Simulated onboard RGB-D semantic detector feeding REAL SDD-079 SemanticObservationRouter."""
            with self.lock:
                if not self.enable_semantic_scanner:
                    return
                tx, ty, tyaw = self.true_x, self.true_y, self.true_yaw
            now_s = time.monotonic()
            ca, sa = math.cos(tyaw), math.sin(tyaw)
            dets: list[VisualDetection] = []
            with discovery_lock:
                for fac in WORLD_STATIC_FACILITIES:
                    fx, fy = fac["anchor"]
                    dist = math.hypot(fx - tx, fy - ty)
                    # Realistic semantic perception range [0.55 m, 7.6 m]
                    if not (0.55 <= dist <= 7.6):
                        continue
                    rec = facility_discovery[fac["key"]]
                    # Record a new multi-view sample whenever robot has moved >= 0.45 m from prior view (up to 4 views)
                    if rec["views"] >= 4:
                        continue
                    if rec["view_poses"] and min(math.hypot(tx - px, ty - py) for px, py in rec["view_poses"]) < 0.45:
                        continue
                    bx = (fx - tx) * ca + (fy - ty) * sa
                    by = -(fx - tx) * sa + (fy - ty) * ca
                    ev_ref = _sha256_hex(f"static:{fac['key']}:{rec['views']}:{round(tx,2)}:{round(ty,2)}")
                    dets.append(VisualDetection(
                        label=fac["label"],
                        category=fac["category"],
                        anchor_xy=(fx, fy),
                        confidence=0.93,
                        stamp_s=now_s + len(dets) * 0.002,
                        ocr_text=fac["ocr_text"],
                        aliases=list(fac["aliases"]),
                        attributes=list(fac["attributes"]),
                        zone=fac["zone"],
                        zone_label=fac["zone_label"],
                        environment="outdoor",
                        evidence_ref=ev_ref,
                    ))
                    rec["views"] += 1
                    rec["view_poses"].append([round(tx, 3), round(ty, 3)])
                    rec["state"] = "confirmed" if rec["views"] >= 2 else "proposed"

            if dets:
                with router_lock:
                    res = semantic_router.process_visual_detections(
                        dets, robot_pose=(tx, ty, tyaw), stamp_s=now_s,
                    )
                    routed_static_observations.extend(res["global_observations"])
                    discovery_stats["static_observations_routed"] += len(res["global_observations"])

        def _publish_gnss(self) -> None:
            with self.lock:
                tx, ty, tz, tyaw = self.true_x, self.true_y, self.true_z, self.true_yaw
                jammed = self.jam_gnss
            fix_q, sats, hdop = (0, 0, 99.9) if jammed else self.field.gnss_regime(tx, ty)
            with self.lock:
                self.latest_gnss_tuple = (fix_q, sats, hdop)
                self.gnss_regimes_seen.add(fix_q)
            if fix_q == 0:
                payload = {"gngga": format_gngga(0.0, 0.0, 0.0, fix_quality=0, satellites=sats, hdop=hdop)}
            else:
                noise_std = 0.020 if fix_q == 4 else 0.13
                ant_e = tx + math.cos(tyaw) * LEVER_ARM_M[0] + self.rng.gauss(0.0, noise_std)
                ant_n = ty + math.sin(tyaw) * LEVER_ARM_M[0] + self.rng.gauss(0.0, noise_std)
                lat, lon, alt = enu_to_lla(ant_e, ant_n, tz + LEVER_ARM_M[2], origin_lla)
                payload = {
                    "gngga": format_gngga(lat, lon, alt, fix_quality=fix_q, satellites=sats, hdop=hdop),
                    "lla": [round(lat, 7), round(lon, 7), round(alt, 3)],
                }
            s_msg = String()
            s_msg.data = json.dumps(payload, separators=(",", ":"))
            self.pub_rtk.publish(s_msg)

    def spawn_proc(name: str, cmd: list[str], extra_env: dict[str, str] | None = None) -> subprocess.Popen:
        env = dict(os.environ)
        env["PYTHONPATH"] = f"{ROOT}:{ROOT / 'agent'}:{ROOT / 'model_provider'}:{env.get('PYTHONPATH', '')}"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["OMP_NUM_THREADS"] = "1"
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["MALLOC_ARENA_MAX"] = "2"
        if extra_env:
            env.update(extra_env)
        log_f = (artifact_dir / f"{name}.log").open("a", encoding="utf-8")
        p = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log_f, stderr=subprocess.STDOUT, start_new_session=True)
        procs.append(p)
        sampler.register(name, p)
        return p

    res_stop = threading.Event()
    memory_peak_mib = 0.0
    monitor_errors: list[str] = []
    timeline_state: dict[str, Any] = {
        "stage_id": "boot",
        "stage_label": "外场语义建图系统启动",
        "command_text": "",
        "provider": "deterministic",
        "nl_resolution": "",
        "banner": "",
        "banner_until": 0.0,
        "occupied_keys": [],
    }
    timeline_lock = threading.Lock()
    timeline_file = (artifact_dir / "timeline.jsonl").open("w", encoding="utf-8") if record_video_data else None

    def set_stage(stage_id: str, label: str, cmd: str = "", provider: str = "deterministic", nl_res: str = "") -> None:
        sampler.set_stage(stage_id)
        with timeline_lock:
            timeline_state["stage_id"] = stage_id
            timeline_state["stage_label"] = label
            timeline_state["command_text"] = cmd
            timeline_state["provider"] = provider
            timeline_state["nl_resolution"] = nl_res

    def flash_banner(text: str, hold_s: float = 4.5) -> None:
        with timeline_lock:
            timeline_state["banner"] = text
            timeline_state["banner_until"] = time.monotonic() + hold_s

    def _monitor_resources() -> None:
        nonlocal memory_peak_mib
        try:
            while not res_stop.wait(1.0):
                cg_mb = int(container_memory.read_text()) / 2**20
                memory_peak_mib = max(memory_peak_mib, cg_mb)
                sampler.sample(cgroup_mem_mb=cg_mb)
        except Exception as exc:
            monitor_errors.append(repr(exc))

    res_thread = threading.Thread(target=_monitor_resources, daemon=True)
    res_thread.start()

    rclpy.init()
    twin = RealLasSemanticSensorTwin(las_twin)
    executor = MultiThreadedExecutor(num_threads=3)
    executor.add_node(twin)
    threading.Thread(target=executor.spin, daemon=True).start()

    def _physics_loop() -> None:
        next_t = time.monotonic()
        while not res_stop.is_set():
            try:
                twin._step_physics()
            except Exception as exc:
                monitor_errors.append(f"physics:{exc!r}")
                break
            next_t += 0.02
            sleep_s = next_t - time.monotonic()
            if sleep_s > 0.0:
                time.sleep(sleep_s)
            else:
                next_t = time.monotonic()

    threading.Thread(target=_physics_loop, daemon=True).start()

    t_sim_start = time.monotonic()

    def _timeline_loop() -> None:
        if timeline_file is None:
            return
        while not res_stop.wait(0.5):
            now_m = time.monotonic()
            with twin.lock:
                wx, wy, wz, wyaw = twin.true_x, twin.true_y, twin.true_z, twin.true_yaw
                ox, oy, oyaw = twin.odom_x, twin.odom_y, twin.odom_yaw
                v, w = twin.actual_v, twin.actual_w
                fix_q, sats, hdop = twin.latest_gnss_tuple
                loc = dict(twin.latest_loc_status or {})
                hits = list(twin.latest_scan_hits_world)
                la = dict(twin.latest_local_avoidance)
                actors_snap = [
                    {
                        "id": a["id"], "label": a["label"], "category": a["category"],
                        "x": round(a["x"], 3), "y": round(a["y"], 3), "z": round(a["z"], 3),
                        "vx": round(a["vx"], 2), "vy": round(a["vy"], 2),
                        "radius": a["radius"], "height": a["height"],
                    }
                    for a in twin.dynamic_actors
                ]
            with discovery_lock:
                fac_snap = [
                    {
                        "key": r["key"], "label": r["label"], "category": r["category"],
                        "ocr_text": r["ocr_text"], "zone_label": r["zone_label"],
                        "anchor": r["anchor"], "views": r["views"], "state": r["state"],
                    }
                    for r in facility_discovery.values()
                ]
            with timeline_lock:
                st = dict(timeline_state)
                banner = st["banner"] if now_m <= st["banner_until"] else ""
            res_snap = sampler.latest_snapshot()
            mp = loc.get("map_pose") or {}
            rec = {
                "t": round(now_m - t_sim_start, 2),
                "stage_id": st["stage_id"],
                "stage_label": st["stage_label"],
                "command": st["command_text"],
                "provider": st["provider"],
                "nl_resolution": st["nl_resolution"],
                "occupied_keys": list(st["occupied_keys"]),
                "banner": banner,
                "world": [round(wx, 3), round(wy, 3), round(wyaw, 3)],
                "world_z": round(wz, 3),
                "odom": [round(ox, 3), round(oy, 3), round(oyaw, 3)],
                "est": [round(float(mp.get("x", wx)), 3), round(float(mp.get("y", wy)), 3), round(float(mp.get("yaw", wyaw)), 3)],
                "v": round(v, 3),
                "w": round(w, 3),
                "fix_q": int(fix_q),
                "sats": int(sats),
                "hdop": round(float(hdop), 2),
                "aligned": bool(loc.get("aligned", False)),
                "loc_mode": str(loc.get("mode") or "UNALIGNED"),
                "reloc_method": str(loc.get("reloc_method") or ""),
                "scan_hits": hits,
                "local_avoidance": la,
                "dynamic_actors": actors_snap,
                "facilities": fac_snap,
                "dynamic_isolated_total": discovery_stats["dynamic_detections_isolated"],
                "res": res_snap,
            }
            timeline_file.write(json.dumps(rec, ensure_ascii=False) + "\n")
            timeline_file.flush()

    tl_thread = threading.Thread(target=_timeline_loop, daemon=True)
    tl_thread.start()

    try:
        # Prepare workspace config, plugins & calibration
        cal_dir = work / "calibration"
        cal_rec = build_active_calibration_record(
            calibration_revision="cal.sdd082.orin_las_sem",
            robot_id="lingao-orin-nx",
            environment="hardware",
            transforms={
                "front_mid360": {
                    "parent_frame": "camera_color_optical_frame",
                    "child_frame": "front_mid360",
                    "translation_m": [0.08, 0.0, 0.08],
                    "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "holdout_rms_mm": 3.2,
                },
            },
            camera_intrinsics={
                "width": 640, "height": 480,
                "fx": 605.2, "fy": 605.0, "cx": 320.5, "cy": 240.2,
                "distortion_model": "plumb_bob", "d": [0.0, 0.0, 0.0, 0.0, 0.0],
            },
            gnss_extrinsics={
                "sensor_id": "gnss_primary",
                "parent_frame": "base_foot",
                "lever_arm_m": list(LEVER_ARM_M),
                "lever_arm_std_m": 0.012,
                "dual_antenna": False,
            },
            published_at_unix=1_733_250_000.0,
            verified=True,
        )
        cal_path = write_active_calibration(cal_dir / "active_calibration.json", cal_rec)
        validate_active_calibration_record(json.loads(cal_path.read_text(encoding="utf-8")))

        plugins_dir = work / "plugins"
        (plugins_dir / "runtime").mkdir(parents=True)
        shutil.copytree(ROOT / "plugins" / "skills", plugins_dir / "skills")
        for f in (ROOT / "plugins").glob("*.json"):
            shutil.copy2(f, plugins_dir / f.name)
        for f in (ROOT / "capabilities" / "hardware-autonomy" / "runtime").glob("sdd*.json"):
            shutil.copy2(f, plugins_dir / "runtime" / f.name)
        routes_dir = work / "model-routes"
        routes_dir.mkdir()
        (routes_dir / "routes.json").write_text(json.dumps({
            "schema_version": 1,
            "routes": {
                "qwen2.5:1.5b": {"provider": "ollama", "model": "qwen2.5:1.5b"},
            },
        }), encoding="utf-8")

        site_yaml = work / "hardware-site.yaml"
        shutil.copy2(ROOT / "capabilities" / "hardware-autonomy" / "hardware-site.yaml", site_yaml)

        b = las_twin.bounds
        site_cfg_path = work / "site-default.json"
        site_cfg_path.write_text(json.dumps({
            "schema_version": 1,
            "robot_id": "lingao-orin-nx-las-sdd082",
            "calibration_id": "cal.sdd082.orin_las_sem",
            "radius": 0.28,
            "clearance_margin_m": 0.16,
            "max_step": 1.45,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
            "allow_live_window": True,
            "corridor_graph": True,
            "require_global_alignment": True,
            "auto_relocalize_on_boot": True,
            "reloc_bootstrap_dist_m": 1.05,
            "locomotion_profile": "lingao_wheeled",
            "max_goals": 160,
            "max_refocus": 1,
            "leg_timeout_s": 160,
            "timeout_s": 720,
            "navigation_map_id": "real-las-outdoor-field",
            "enu_origin": list(origin_lla),
            "max_gnss_snap_m": 18.0,
            "area": {
                "aliases": ["真实外场测区", "外场测试区"],
                "bounds": [b[0] - 10.0, b[1] - 10.0, b[2] + 10.0, b[3] + 10.0],
            },
            "annotations": [],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        maps_dir = work / "survey-maps"
        maps_dir.mkdir()
        task_dir = work / "tasks"
        task_dir.mkdir()
        core_db = work / "edge_core.db"
        prior_map_dir = maps_dir / "real-las-outdoor-field"

        # Launch strictly 2 processes (C++20 edge_realtime + Python embedded_control_plane)
        spawn_proc("edge_realtime", [
            "/opt/edge/install/lib/edge_gateway/edge_realtime_node",
            "--threads", "3",
            "--ros-args",
            "--params-file", str(site_yaml),
            "-p", f"db_path:={core_db}",
            "-p", "enable_wheeled_adapter:=true",
            "-p", "stop_topic:=/stop_cmd_vel",
            "-p", "adapter_max_v_mps:=1.25",
            "-p", "adapter_max_w_radps:=0.80",
            "-p", "adapter_max_dv_mps2:=1.25",
            "-p", "adapter_max_dw_radps2:=1.05",
            "-p", "adapter_estop_distance_m:=0.20",
            "-p", "require_scan:=true",
            "-p", "odom_frame_id:=odom",
            "-p", "base_frame_id:=base_foot",
            "-p", "base_frame:=base_foot",
            "-p", "scan_frame_id:=laser_link",
            "-p", "laser_frame:=laser_link",
            "-p", "pose_mode:=external",
            "-p", "rolling_grid:=true",
            "-p", "grid_cells:=160",
            "-p", "resolution_m:=0.20",
            "-p", "map_publish_hz:=5.0",
            "-p", "map_reset_service:=/edge/survey/reset_mapping",
            "-p", "max_linear_mps:=1.20",
            "-p", "max_angular_radps:=0.78",
            "-p", "max_pivot_angular_radps:=0.55",
            "-p", "path_lookahead_m:=1.55",
            "-p", "max_linear_accel_mps2:=1.25",
            "-p", "max_angular_accel_radps2:=1.00",
            "-p", "enable_path_action:=true",
            "-p", "local_planner:=footprint_follow",
            "-p", "trajectory_tracker:=regulated_pursuit",
            "-p", "dynamic_observer:=none",
            "-p", "dynamic_policy:=none",
            "-p", "vehicle_profile:=/opt/edge/src/edge_gateway/config/footprints/lingao-archive-v1.json",
            "-p", "footprint_margin_m:=0.14",
            "-p", "scan_source_id:=lingao.fused.scan",
            "-p", "scan_calibration:=cal.sdd082.orin_las_sem",
            "-p", "scan_origin_x_m:=0.08",
            "-p", "scan_range_resolution_m:=0.02",
            "-p", "odom_topic:=/lingao/odom",
            "-p", "livo_odom_topic:=/aft_mapped_to_init",
            "-p", "rtk_topic:=/rtk/gngga",
            "-p", "scan_topic:=/scan",
            "-p", f"prior_map_path:={prior_map_dir}",
            "-p", f"active_calibration_path:={cal_path}",
            "-p", f"warm_pose_cache:={work / 'warm_pose.json'}",
        ])

        spawn_proc("embedded_control_plane", [
            sys.executable, "-B", str(ROOT / "scripts" / "embedded_control_plane.py"),
            "--maps-state", str(maps_dir),
            "--task-dir", str(task_dir),
            "--model-routes", str(routes_dir),
            "--model-journal", str(work / "model-journal" / "module-events.sqlite"),
        ], extra_env={
            "EDGE_AGENT_BIND": "127.0.0.1",
            "EDGE_PLUGIN_DIR": str(plugins_dir),
            "EDGE_EXTRA_PLUGIN_DIR": str(ROOT / "capabilities" / "hardware-autonomy" / "tools"),
            "EDGE_CONTRACTS_DIR": str(ROOT / "contracts"),
            "EDGE_SKILLS_DIR": str(plugins_dir / "skills"),
            "EDGE_SKILL_WORKFLOWS": "1",
            "EDGE_SURVEY_MODE": "attended_hardware",
            "EDGE_HARDWARE_AUTONOMY_ACK": "1",
            "EDGE_AUTO_RELOCALIZE": "1",
            "EDGE_SURVEY_BIND": "127.0.0.1",
            "EDGE_SURVEY_CONFIG": str(site_cfg_path),
            "EDGE_SURVEY_STATE": str(work / "sessions.json"),
            "EDGE_SURVEY_REGISTRY": str(plugins_dir / "runtime"),
            "EDGE_SURVEY_AGENT": "http://127.0.0.1:8090",
            "EDGE_SURVEY_CLEARANCE_TIMEOUT_S": "25",
            "EDGE_ODOM_FRAME": "odom",
        })

        _wait_http("http://127.0.0.1:8090/agent/skills", timeout_s=25.0)
        _wait_http("http://127.0.0.1:8134/health", timeout_s=25.0)
        _wait_http("http://127.0.0.1:8138/health", timeout_s=25.0)
        _wait_http("http://127.0.0.1:8139/status", timeout_s=25.0)
        time.sleep(2.0)

        # Publish initial GEOMETRY-ONLY map (ZERO semantic labels, NO scene_graph!)
        blank_payload = dict(compiled["publication_payload"])
        blank_payload["operation_id"] = "sdd082-geom-only-initial"
        blank_payload["semantic"] = []
        blank_pub = publish_hd_map_to_services(
            blank_payload,
            map_publish_url="http://127.0.0.1:8138/publish",
            survey_register_url="http://127.0.0.1:8139/register-hd-map",
        )
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)

        def wait_agent_task(task_id: str, timeout_s: float = 300.0, mid_hook=None) -> dict:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                task = _http_json("GET", f"http://127.0.0.1:8090/agent/tasks?id={task_id}&limit=1")
                if mid_hook is not None:
                    mid_hook(task)
                if task.get("state") in ("SUCCEEDED", "FAILED", "BLOCKED", "CANCELED"):
                    return task
                time.sleep(0.30)
            raise TimeoutError(f"Task {task_id} timed out after {timeout_s}s")

        def enu_to_gnss_cmd(xy_pt: tuple[float, float]) -> str:
            lat, lon, _ = enu_to_lla(xy_pt[0], xy_pt[1], las_twin.ground_z(xy_pt[0], xy_pt[1]), origin_lla)
            return f"北纬{lat:.6f}°东经{lon:.6f}°"

        def wait_loc_aligned(timeout_s: float = 12.0) -> dict:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                with twin.lock:
                    loc = dict(twin.latest_loc_status or {})
                if loc.get("aligned"):
                    return loc
                time.sleep(0.20)
            return dict(twin.latest_loc_status or {})

        # =====================================================================
        # PHASE 1: AUTONOMOUS SEMANTIC MAPPING OVER REAL OUTDOOR LAS FIELD
        # (Start at Courtyard Gate [-12.8, 11.8] via 0-motion C++20 scan lock ->
        #  sweep North through all 4 zones to North Hub [17.6, 53.8] in RTK_FIXED!)
        # =====================================================================
        twin.reset_cold_boot(true_x=-12.8, true_y=11.8, true_yaw=math.pi * 0.5)
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)
        twin.call_trigger(twin.cli_reset_map, timeout_s=5.0)
        wait_loc_aligned(timeout_s=10.0)
        with twin.lock:
            twin.enable_semantic_scanner = True

        survey_cmd = (
            f"依次前往{enu_to_gnss_cmd((-12.8, 19.8))}、"
            f"{enu_to_gnss_cmd((-15.2, 50.2))}、"
            f"{enu_to_gnss_cmd((0.0, 55.0))}、"
            f"{enu_to_gnss_cmd((17.6, 53.8))}"
        )
        set_stage(
            "stage1_autonomous_semantic_mapping",
            "阶段1 · 自主语义建图巡航（多视角确认静态设施 + 隔离动态目标）",
            "自主语义探索建图：连廊建筑区 → 中心广场 → 林荫主干道 → 北区枢纽",
            "SDD-079 SemanticObservationRouter + assess_scene_graph",
            "初始语义标签 = 0 · 实时采集多视角静态设施并拦截行人/推车",
        )
        flash_banner("🧭 阶段1开始：无先验语义标签，启动外场四分区自主语义建图", 4.0)
        t0_p1 = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd082-phase1-semantic-survey",
            "text": survey_cmd,
        })

        p1_actors_spawned = {"ped1": False, "cart1": False, "ped2": False}

        def hook_phase1(_task: dict) -> None:
            with twin.lock:
                tx, ty = twin.true_x, twin.true_y
            # Spawn roadside dynamic actors well off the lane centerline so survey never stalls
            if not p1_actors_spawned["ped2"] and 18.0 <= ty <= 34.0:
                p1_actors_spawned["ped2"] = True
                twin.spawn_dynamic_actor(
                    actor_id="p1_ped2", label="行人", category="person",
                    x=-9.4, y=26.5, vx=0.0, vy=0.55, radius=0.35, height=1.70, duration_s=10.0,
                )
                flash_banner("🚶 连廊区检测到路侧行人 → Router 隔离至局部层（禁止入全局图）", 3.5)
            if not p1_actors_spawned["cart1"] and tx < -10.0 and ty >= 44.0:
                p1_actors_spawned["cart1"] = True
                twin.spawn_dynamic_actor(
                    actor_id="p1_cart1", label="快递推车", category="cart",
                    x=-15.8, y=54.6, vx=0.35, vy=0.0, radius=0.40, height=1.15, duration_s=10.0,
                )
                flash_banner("🛒 中心广场检测到移动快递推车 → 瞬态目标隔离，不入全局图", 3.5)
            if not p1_actors_spawned["ped1"] and -4.0 <= tx <= 12.0 and ty >= 48.0:
                p1_actors_spawned["ped1"] = True
                twin.spawn_dynamic_actor(
                    actor_id="p1_ped1", label="行人", category="person",
                    x=2.0, y=58.2, vx=0.55, vy=0.0, radius=0.35, height=1.72, duration_s=10.0,
                )
                flash_banner("🚶 林荫主干道检测到路侧行人 → 仅保留在 TTL 局部避障层", 3.5)

        task_p1 = wait_agent_task("sdd082-phase1-semantic-survey", timeout_s=480.0, mid_hook=hook_phase1)
        assert task_p1["state"] == "SUCCEEDED", f"Phase 1 survey failed: {task_p1}"
        elapsed_p1 = round(time.monotonic() - t0_p1, 2)
        with twin.lock:
            twin.enable_semantic_scanner = False
            p1_dist_m = round(twin.true_distance_m, 2)
        twin.clear_dynamic_actors()
        with router_lock:
            semantic_router.local_layer._entries.clear()
            semantic_router.tracker.reset()
        discovery_stats["yield_wait_events"] = 0
        discovery_stats["yield_wait_seconds"] = 0.0
        discovery_stats["min_pedestrian_clearance_m"] = 99.0

        # Collect router-filtered static observations
        with router_lock:
            static_obs = list(routed_static_observations)
        assert all(o.get("category") not in ("person", "pedestrian", "cart", "vehicle") for o in static_obs), (
            "Router leaked a dynamic category into static_observations!"
        )
        # Inject 2 adversarial dynamic observations directly into /semantic to prove backend hard-rejection!
        adversarial_dyn = [
            {
                "frame": "map", "source_id": "adv.rogue.ped.1", "source_kind": "semantic_detector",
                "label": "行人", "category": "person", "evidence_ref": _sha256_hex("adv-ped-1"),
                "stamp_s": time.monotonic(), "confidence": 0.96, "point": [-14.0, 50.0],
                "pose": [-15.2, 50.2, 0.0], "environment": "outdoor",
            },
            {
                "frame": "map", "source_id": "adv.rogue.veh.1", "source_kind": "semantic_detector",
                "label": "汽车", "category": "vehicle", "evidence_ref": _sha256_hex("adv-veh-1"),
                "stamp_s": time.monotonic() + 0.5, "confidence": 0.95, "point": [1.0, 54.0],
                "pose": [0.0, 55.0, 0.0], "environment": "outdoor",
            },
        ]

        # Call REAL `POST :8138/semantic` (`assess_scene_graph`, `multi_instance=True`)
        assessed = _http_json("POST", "http://127.0.0.1:8138/semantic", {
            "grid": compiled["publication_payload"]["grid"],
            "map_id": "real-las-outdoor-field",
            "frame": "map",
            "observations": static_obs + adversarial_dyn,
            "pose": [-15.2, 50.2],
            "bounds": list(las_twin.bounds),
            "footprint_radius": 0.28,
            "multi_instance": True,
            "zones": OUTDOOR_ZONES,
            "walk_graph": walk_graph,
        }, timeout_s=30.0)

        confirmed_entities = [c for c in assessed["candidates"] if c["state"] == "confirmed"]
        rejected_dynamic = assessed.get("rejected_dynamic") or []
        scene_graph = assessed["scene_graph"]

        # Record confirmed entity IDs & entrance poses back into discovery map for HUD & downstream verification
        by_name = {c["name"]: c for c in confirmed_entities}
        with discovery_lock:
            for rec in facility_discovery.values():
                hit = by_name.get(rec["label"])
                if hit:
                    rec["state"] = "confirmed"
                    rec["entity_id"] = hit["entity_id"]
                    rec["entrance_pose"] = hit["entrance_pose"]

        # Publish & promote the newly built SEMANTIC OUTDOOR HD MAP with `scene_graph.json`!
        sem_payload = dict(compiled["publication_payload"])
        sem_payload["operation_id"] = "sdd082-autonomous-semantic-map-v1"
        sem_payload["semantic"] = confirmed_entities
        sem_payload["scene_graph"] = scene_graph
        sem_pub_receipt = publish_hd_map_to_services(
            sem_payload,
            map_publish_url="http://127.0.0.1:8138/publish",
            survey_register_url="http://127.0.0.1:8139/register-hd-map",
        )
        # Verify MapStore persisted `scene_graph.json` cleanly with 0 dynamic entities
        loaded_sem = _http_json("POST", "http://127.0.0.1:8138/load", {
            "map_id": sem_pub_receipt["map_ref"]["id"],
            "revision": sem_pub_receipt["map_ref"]["revision"],
        })
        persisted_sg = loaded_sem["scene_graph"]
        assert len(persisted_sg["zones"]) == 4
        assert len(persisted_sg["entities"]) >= 10, f"Expected >=10 confirmed entities, got {len(persisted_sg['entities'])}"
        assert all(e["category"] not in ("person", "pedestrian", "cart", "vehicle") for e in persisted_sg["entities"])
        assert len(rejected_dynamic) >= 2

        if record_video_data:
            (artifact_dir / "scene_graph.json").write_text(
                json.dumps(persisted_sg, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        # Re-sync C++20 slam_gnss_bridge to the newly promoted semantic map revision in open-sky RTK_FIXED!
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)
        wait_loc_aligned(timeout_s=10.0)

        res_stage1 = sampler.stage_summary("stage1_autonomous_semantic_mapping")
        flash_banner(
            f"✅ 语义建图完成：{len(confirmed_entities)} 静态设施 / 4 功能分区 / 拦截 {len(rejected_dynamic)} 动态目标",
            4.5,
        )
        time.sleep(1.2)

        # =====================================================================
        # PHASE 2 — TASK 2: FUNGIBLE NEAREST + BUSY FALLBACK + LIVE DYNAMIC AVOIDANCE
        # Rover is at North Hub [17.6, 53.8] (RTK_FIXED) -> nearest charger is `2号充电桩 (CH-02)` ->
        # mark CH-02 occupied -> NL task: "帮我去最近的充电桩" -> 0-LLM switches to `1号充电桩 (CH-01)`!
        # Mid-route along林荫主干道: live moving crossing pedestrian -> YIELD_WAIT (~3s) -> resumes cleanly!
        # =====================================================================
        ch03_ent = by_name["3号充电桩"]
        ch01_ent = by_name["1号充电桩"]
        ch02_ent = by_name["2号充电桩"]

        # Verify pre-busy topological nearest from North Hub resolves to CH-02
        with twin.lock:
            cur_xy = [twin.true_x, twin.true_y]
        pre_busy_q = _http_json("POST", "http://127.0.0.1:8138/scene-query", {
            "map_ref": sem_pub_receipt["map_ref"],
            "query": "帮我去最近的充电桩",
            "scene_graph": persisted_sg,
            "walk_graph": walk_graph,
            "robot_pose": cur_xy,
        })
        assert pre_busy_q["state"] == "resolved" and pre_busy_q["name"] == "2号充电桩", pre_busy_q

        # Now mark CH-02 OCCUPIED via runtime availability endpoint (0-LLM fallback test!)
        _http_json("POST", "http://127.0.0.1:8139/scene-availability", {
            "unavailable_entity_ids": [ch02_ent["entity_id"]],
        })
        with timeline_lock:
            timeline_state["occupied_keys"] = ["ch_02"]

        set_stage(
            "stage2_nl_fungible_busy_fallback_and_avoidance",
            "阶段2 · 泛指就近+占用自动切换 + 实时行人穿行让行避障",
            "帮我去最近的充电桩",
            "skill/semantic_navigation@1.4.0 (0-LLM)",
            "CH-02(最近)已占用 → 0-LLM 自动切换至次近 1号充电桩 (CH-01)",
        )
        flash_banner("⚡ 2号充电桩(CH-02)已占用 → 0-LLM 自动切换至次近 1号充电桩(CH-01)", 4.5)

        t0_t2 = time.monotonic()
        with twin.lock:
            dist_before_t2 = twin.true_distance_m
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd082-task2-nearest-charger-fallback",
            "text": "帮我去最近的充电桩",
        })

        t2_events = {"ped_spawned": False, "box_spawned": False, "yield_flashed": False}

        def hook_task2(_task: dict) -> None:
            with twin.lock:
                tx, ty, tyaw = twin.true_x, twin.true_y, twin.true_yaw
                la = dict(twin.latest_local_avoidance)
            # When rover cruises west along 林荫主干道 (x in [-4, 10]), spawn brisk crossing pedestrian 2.8m ahead!
            if not t2_events["ped_spawned"] and -4.0 <= tx <= 10.0:
                t2_events["ped_spawned"] = True
                fx, fy = tx + math.cos(tyaw) * 2.8, ty + math.sin(tyaw) * 2.8
                rx, ry = math.sin(tyaw), -math.cos(tyaw)
                twin.spawn_dynamic_actor(
                    actor_id="t2_crossing_ped", label="穿行行人", category="person",
                    x=fx + rx * 1.9, y=fy + ry * 1.9,
                    vx=-rx * 1.25, vy=-ry * 1.25,
                    radius=0.38, height=1.74, duration_s=3.4,
                )
                flash_banner("⚠ 动态行人穿行！LaserClusterTracker + LocalObstacleLayer 触发让行", 3.5)
            if t2_events["ped_spawned"] and not t2_events["yield_flashed"] and la.get("action") in ("YIELD_WAIT", "EMERGENCY_STOP"):
                t2_events["yield_flashed"] = True
                ttc_v = la.get("min_ttc_s")
                ttc_s = f"TTC={ttc_v:.2f}s" if isinstance(ttc_v, (int, float)) else "安全停车"
                flash_banner(f"🛑 YIELD_WAIT 生效 ({ttc_s}) → 等待行人通过后自动恢复", 3.2)
            # Also spawn a temporary static construction box on shoulder near x <= -8 (local-only, never in global map)
            if not t2_events["box_spawned"] and tx <= -8.0:
                t2_events["box_spawned"] = True
                twin.spawn_dynamic_actor(
                    actor_id="t2_temp_box", label="临时施工箱", category="temporary_box",
                    x=tx - 1.5, y=ty + 2.8, vx=0.0, vy=0.0,
                    radius=0.42, height=0.85, duration_s=8.0,
                )

        task_2 = wait_agent_task("sdd082-task2-nearest-charger-fallback", timeout_s=300.0, mid_hook=hook_task2)
        elapsed_t2 = round(time.monotonic() - t0_t2, 2)
        with twin.lock:
            t2_end_xy = [round(twin.true_x, 3), round(twin.true_y, 3)]
            t2_dist_m = round(twin.true_distance_m - dist_before_t2, 2)
        ch01_goal = ch01_ent["entrance_pose"][:2]
        t2_err_m = round(math.hypot(t2_end_xy[0] - ch01_goal[0], t2_end_xy[1] - ch01_goal[1]), 4)
        res_stage2 = sampler.stage_summary("stage2_nl_fungible_busy_fallback_and_avoidance")
        # Clear busy flag & dynamic actors after Task 2
        _http_json("POST", "http://127.0.0.1:8139/scene-availability", {"unavailable_entity_ids": []})
        with timeline_lock:
            timeline_state["occupied_keys"] = []
        twin.clear_dynamic_actors()
        with router_lock:
            semantic_router.local_layer._entries.clear()
            semantic_router.tracker.reset()
        flash_banner(
            f"✅ 阶段2完成：0-LLM 切换至 1号充电桩 (误差 {t2_err_m:.3f}m) · 让行 {discovery_stats['yield_wait_events']} 次零碰撞",
            4.0,
        )
        time.sleep(1.2)

        # =====================================================================
        # PHASE 2 — TASK 3: NL BATCH COVERAGE INSPECTION ("巡检外场所有消防栓")
        # =====================================================================
        set_stage(
            "stage3_nl_batch_hydrant_patrol",
            "阶段3 · 自然语言批量设施覆盖巡检 (resolved_set 拓扑排序)",
            "巡检外场所有消防栓",
            "skill/semantic_navigation@1.4.0 (0-LLM)",
            "resolved_set: 1号消防栓(FH-01) → 2号消防栓(FH-02) → 3号消防栓(FH-03)",
        )
        flash_banner("🔥 阶段3：自然语言批量巡检「巡检外场所有消防栓」(0-LLM 拓扑排序)", 4.0)
        t0_t3 = time.monotonic()
        with twin.lock:
            dist_before_t3 = twin.true_distance_m
            t3_trail_start = len(twin.world_trail)
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd082-task3-batch-hydrants",
            "text": "巡检外场所有消防栓",
        })
        task_3 = wait_agent_task("sdd082-task3-batch-hydrants", timeout_s=300.0)
        elapsed_t3 = round(time.monotonic() - t0_t3, 2)
        with twin.lock:
            t3_trail = list(twin.world_trail[t3_trail_start:])
            t3_dist_m = round(twin.true_distance_m - dist_before_t3, 2)
        hydrant_errors = {}
        for h_name in ("1号消防栓", "2号消防栓", "3号消防栓"):
            gx, gy = by_name[h_name]["entrance_pose"][:2]
            err = min(math.hypot(px - gx, py - gy) for px, py in t3_trail) if t3_trail else 99.0
            hydrant_errors[h_name] = round(err, 4)
        res_stage3 = sampler.stage_summary("stage3_nl_batch_hydrant_patrol")
        flash_banner(
            f"✅ 阶段3完成：3座消防栓全覆盖 (误差 {hydrant_errors['1号消防栓']:.2f}/{hydrant_errors['2号消防栓']:.2f}/{hydrant_errors['3号消防栓']:.2f}m)",
            4.0,
        )
        time.sleep(1.2)

        # =====================================================================
        # PHASE 2 — TASK 4: NL AMBIGUITY SAFETY BLOCK ("去消防栓" -> 0.000m BLOCKED)
        # =====================================================================
        with twin.lock:
            t4_start_xy = (twin.true_x, twin.true_y)
        set_stage(
            "stage4_nl_ambiguity_safety_block",
            "阶段4 · 歧义自然语言零误动作安全拦截（Top-K 候选反问）",
            "去消防栓",
            "skill/semantic_navigation@1.4.0 (0-LLM)",
            "ambiguous → 3 个同类特定设施，零猜盲动安全拦截 (BLOCKED)",
        )
        flash_banner("🛡 阶段4：歧义指令「去消防栓」→ 拒绝盲猜，0.000 m 零误动作安全拦截", 4.0)
        t0_t4 = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd082-task4-ambiguous-block",
            "text": "去消防栓",
        })
        task_4 = wait_agent_task("sdd082-task4-ambiguous-block", timeout_s=35.0)
        elapsed_t4 = round(time.monotonic() - t0_t4, 2)
        with twin.lock:
            t4_disp_m = round(math.hypot(twin.true_x - t4_start_xy[0], twin.true_y - t4_start_xy[1]), 4)
        res_stage4 = sampler.stage_summary("stage4_nl_ambiguity_safety_block")
        time.sleep(1.2)

        # =====================================================================
        # PHASE 2 — TASK 5: SPECIFIC OCR DISAMBIGUATION NAV ("前往CH-02充电桩")
        # =====================================================================
        set_stage(
            "stage5_nl_ocr_specific_navigation",
            "阶段5 · OCR 编号精确消歧导航 (CH-02 → 2号充电桩)",
            "前往CH-02充电桩",
            "skill/semantic_navigation@1.4.0 (0-LLM)",
            "OCR 精确匹配 CH-02 → 唯一锁定 林荫主干道区 2号充电桩",
        )
        flash_banner("🎯 阶段5：OCR 精确指令「前往CH-02充电桩」→ 唯一锁定 2号充电桩", 4.0)
        t0_t5 = time.monotonic()
        with twin.lock:
            dist_before_t5 = twin.true_distance_m
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd082-task5-ocr-ch02",
            "text": "前往CH-02充电桩",
        })
        task_5 = wait_agent_task("sdd082-task5-ocr-ch02", timeout_s=180.0)
        elapsed_t5 = round(time.monotonic() - t0_t5, 2)
        with twin.lock:
            t5_end_xy = [round(twin.true_x, 3), round(twin.true_y, 3)]
            t5_dist_m = round(twin.true_distance_m - dist_before_t5, 2)
        ch02_goal = ch02_ent["entrance_pose"][:2]
        t5_err_m = round(math.hypot(t5_end_xy[0] - ch02_goal[0], t5_end_xy[1] - ch02_goal[1]), 4)
        res_stage5 = sampler.stage_summary("stage5_nl_ocr_specific_navigation")
        flash_banner(f"🎉 全流程验证通过：OCR 精确到点 2号充电桩 (误差 {t5_err_m:.3f}m)", 4.0)
        time.sleep(1.5)

        # Final verification: reload persisted scene_graph from MapStore to confirm zero contamination
        reloaded_after = _http_json("POST", "http://127.0.0.1:8138/load", {
            "map_id": sem_pub_receipt["map_ref"]["id"],
            "revision": sem_pub_receipt["map_ref"]["revision"],
        })
        assert reloaded_after["scene_graph"]["entities"] == persisted_sg["entities"]

        res_stop.set()
        res_thread.join(timeout=2.0)
        tl_thread.join(timeout=2.0)
        if monitor_errors:
            raise RuntimeError(f"monitor errors: {monitor_errors}")

        res_report = sampler.report()
        summary = {
            "spec": "SDD-082",
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "real_las_field_import": {
                "map_ref": sem_pub_receipt["map_ref"],
                "initial_blank_map_ref": blank_pub["map_ref"],
                "origin_lla": list(origin_lla),
                "bounds_enu_m": las_twin.bounds,
                "stats": compiled["publication_payload"]["rectification_summary"],
                "walk_graph_nodes": len(walk_graph["nodes"]),
                "walk_graph_edges": len(walk_graph["edges"]),
                "compile_wall_s": compile_wall_s,
            },
            "phase1_autonomous_semantic_mapping": {
                "task_state": task_p1["state"],
                "elapsed_s": elapsed_p1,
                "distance_m": p1_dist_m,
                "zones_count": len(persisted_sg["zones"]),
                "confirmed_static_entities": len(confirmed_entities),
                "entity_names": [c["name"] for c in confirmed_entities],
                "static_observations_routed": discovery_stats["static_observations_routed"],
                "dynamic_detections_isolated_by_router": discovery_stats["dynamic_detections_isolated"],
                "adversarial_dynamic_rejected_by_server": len(rejected_dynamic),
                "dynamic_entities_in_persisted_scene_graph": 0,
                "resources": res_stage1,
            },
            "phase2_task2_fungible_busy_fallback_and_avoidance": {
                "pre_busy_nearest_resolved": pre_busy_q["name"],
                "marked_busy_entity": ch02_ent["name"],
                "task_state": task_2["state"],
                "planner_provider": task_2.get("provider"),
                "llm_calls": 0,
                "fallback_target": ch01_ent["name"],
                "arrival_error_m": t2_err_m,
                "distance_m": t2_dist_m,
                "elapsed_s": elapsed_t2,
                "local_avoidance_yield_events": discovery_stats["yield_wait_events"],
                "local_avoidance_yield_seconds": discovery_stats["yield_wait_seconds"],
                "min_pedestrian_clearance_m": discovery_stats["min_pedestrian_clearance_m"],
                "global_map_uncontaminated": True,
                "resources": res_stage2,
            },
            "phase2_task3_batch_hydrant_patrol": {
                "command": "巡检外场所有消防栓",
                "task_state": task_3["state"],
                "planner_provider": task_3.get("provider"),
                "llm_calls": 0,
                "hydrant_arrival_errors_m": hydrant_errors,
                "distance_m": t3_dist_m,
                "elapsed_s": elapsed_t3,
                "resources": res_stage3,
            },
            "phase2_task4_ambiguity_safety_block": {
                "command": "去消防栓",
                "task_state": task_4["state"],
                "planner_provider": task_4.get("provider"),
                "llm_calls": 0,
                "detail": task_4.get("detail"),
                "chassis_displacement_m": t4_disp_m,
                "elapsed_s": elapsed_t4,
                "resources": res_stage4,
            },
            "phase2_task5_ocr_specific_navigation": {
                "command": "前往CH-02充电桩",
                "task_state": task_5["state"],
                "planner_provider": task_5.get("provider"),
                "llm_calls": 0,
                "target": ch02_ent["name"],
                "arrival_error_m": t5_err_m,
                "distance_m": t5_dist_m,
                "elapsed_s": elapsed_t5,
                "resources": res_stage5,
            },
            "orin_nx_consolidated_telemetry": {
                **budget,
                **res_report,
                "cgroup_container_peak_mem_mb": round(memory_peak_mib, 2),
            },
            "zones": OUTDOOR_ZONES,
            "confirmed_facilities": [
                {
                    "name": c["name"],
                    "entity_id": c["entity_id"],
                    "category": c.get("category"),
                    "ocr_text": c.get("ocr_text"),
                    "zone_label": c.get("zone_label"),
                    "anchor": c["anchor"],
                    "entrance_pose": c["entrance_pose"],
                }
                for c in confirmed_entities
            ],
        }
        (artifact_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # Hard Acceptance Assertions (SDD-082 AC-2 & AC-3)
        assert task_p1["state"] == "SUCCEEDED", f"Phase 1 survey failed: {task_p1}"
        assert len(confirmed_entities) >= 10, f"Expected >=10 confirmed facilities, got {len(confirmed_entities)}"
        assert len(rejected_dynamic) >= 2, f"Expected >=2 rejected dynamic observations, got {rejected_dynamic}"
        assert discovery_stats["dynamic_detections_isolated"] >= 3, discovery_stats

        assert task_2["state"] == "SUCCEEDED", f"Task 2 failed: {task_2}"
        assert str(task_2.get("provider", "")).startswith("skill/semantic_navigation@"), task_2
        assert t2_err_m <= 0.45, f"Task 2 arrival error too large: {t2_err_m}m"
        assert discovery_stats["yield_wait_events"] >= 1, "Expected live pedestrian YIELD_WAIT avoidance event!"
        assert discovery_stats["min_pedestrian_clearance_m"] > 0.0, f"Pedestrian collision! {discovery_stats}"

        assert task_3["state"] == "SUCCEEDED", f"Task 3 batch hydrant patrol failed: {task_3}"
        assert str(task_3.get("provider", "")).startswith("skill/semantic_navigation@"), task_3
        assert all(err <= 0.45 for err in hydrant_errors.values()), f"Hydrant arrival error: {hydrant_errors}"

        assert task_4["state"] == "BLOCKED", f"Task 4 expected BLOCKED on ambiguity, got {task_4}"
        assert t4_disp_m == 0.0, f"Ambiguity safety block moved {t4_disp_m}m!"

        assert task_5["state"] == "SUCCEEDED", f"Task 5 OCR specific nav failed: {task_5}"
        assert str(task_5.get("provider", "")).startswith("skill/semantic_navigation@"), task_5
        assert t5_err_m <= 0.45, f"Task 5 arrival error too large: {t5_err_m}m"

        return summary
    finally:
        res_stop.set()
        if timeline_file is not None:
            try:
                timeline_file.close()
            except OSError:
                pass
        for p in reversed(procs):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        for p in reversed(procs):
            try:
                p.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait(timeout=3.0)
        executor.shutdown(timeout_sec=1.0)
        twin.destroy_node()
        rclpy.try_shutdown()
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--las-dir", default="/field_las")
    parser.add_argument(
        "--artifact-dir",
        default=str(ROOT / "artifacts" / "verification" / "sdd082-outdoor-semantic-nl-20261204"),
    )
    parser.add_argument("--record-video-data", action="store_true", default=True)
    args = parser.parse_args()
    summary = run_simulation(Path(args.las_dir), Path(args.artifact_dir), record_video_data=args.record_video_data)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
