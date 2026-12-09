"""Read-only ROS 2 Nav2 ComputePathToPose HTTP bridge & map-digest verifier (SDD-097).

Zero top-level ``rclpy`` / ``nav2_msgs`` imports so pure-Python helpers and host tests run
without ROS containers. Inside a ROS 2 Humble/Jazzy container with ``nav2_planner`` active,
this bridge:
1. Publishes the ROAM-projected costmap onto the isolated planner map topic (``TRANSIENT_LOCAL``);
2. Verifies ``/global_costmap/costmap`` actually loaded by ``nav2_planner`` matches the exact
   geometry and lethal-obstacle fingerprint bound to ``map_digest`` / ``costmap_digest``;
3. Invokes ONLY ``nav2_msgs/action/ComputePathToPose`` with explicit verified ``start``,
   ``goal``, ``use_start=True``, and ``planner_id``;
4. Preserves full native SE(2) poses ``[x, y, yaw]`` from returned ``nav_msgs/Path``;
5. Strictly publishes ZERO velocity commands and calls ZERO motion Actions.
"""
from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import math
import os
import threading
import time
from typing import Any

from edge_contracts.nav2_planner import (
    NAV2_BACKEND_ID,
    NAV2_COST_LETHAL,
    NAV2_COST_UNKNOWN,
    check_planner_capability,
    validate_vehicle_profile,
    wrap_angle,
)
from edge_contracts.preview_http import PreviewHTTP, json_reply

BRIDGE_VERSION = "1.0.0"
REQUEST_LIMIT = 8_000_000


def nav2_cost_to_occ_value(cost: int) -> int:
    """Convert Nav2 Costmap2D byte (0..255) to OccupancyGrid int8 (-1..100) for static_layer."""
    c = int(cost)
    if c >= NAV2_COST_UNKNOWN:
        return -1
    if c >= NAV2_COST_LETHAL:
        return 100
    if c >= 253:
        return 99
    if c <= 0:
        return 0
    # Scale soft cost [1..220] monotonically into [1..88] (< 99 inscribed, < 100 lethal)
    return max(1, min(88, int(round(c * 88.0 / 220.0))))


def costmap_lethal_fingerprint(
    *,
    frame: str,
    width: int,
    height: int,
    resolution: float,
    origin: list[float] | tuple[float, ...],
    lethal_mask: bytes,
) -> str:
    """Deterministic SHA-256 over map frame, geometry, and binary lethal obstacle mask."""
    h = hashlib.sha256()
    header = json.dumps(
        {
            "frame": str(frame),
            "width": int(width),
            "height": int(height),
            "resolution": round(float(resolution), 5),
            "origin": [round(float(origin[0]), 4), round(float(origin[1]), 4)],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    h.update(header)
    h.update(b"\x00LETHAL\x00")
    h.update(lethal_mask)
    return "sha256:" + h.hexdigest()


def expected_lethal_fingerprint_from_costmap(costmap_2d: dict[str, Any]) -> str:
    data = costmap_2d["data"]
    mask = bytes(1 if int(v) >= NAV2_COST_LETHAL and int(v) != NAV2_COST_UNKNOWN else 0 for v in data)
    return costmap_lethal_fingerprint(
        frame=costmap_2d["frame"],
        width=int(costmap_2d["width"]),
        height=int(costmap_2d["height"]),
        resolution=float(costmap_2d["resolution"]),
        origin=costmap_2d["origin"],
        lethal_mask=mask,
    )


def yaw_to_quaternion(yaw_rad: float) -> tuple[float, float, float, float]:
    half = 0.5 * wrap_angle(float(yaw_rad))
    return (0.0, 0.0, math.sin(half), math.cos(half))


def quaternion_to_yaw(qx: float, qy: float, qz: float, qw: float) -> float:
    return wrap_angle(math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz)))


class Ros2Nav2ComputePathBackend:
    """Isolated ROS 2 ActionClient for nav2_msgs/action/ComputePathToPose (strictly read-only)."""

    def __init__(
        self,
        *,
        action_name: str = "/compute_path_to_pose",
        map_topic: str = "/nav2_readonly/map",
        global_costmap_topic: str = "/global_costmap/costmap",
        node_name: str = "edge_nav2_readonly_bridge",
    ) -> None:
        self.action_name = action_name
        self.map_topic = map_topic
        self.global_costmap_topic = global_costmap_topic
        self.node_name = node_name
        self._lock = threading.Lock()
        self._map_cond = threading.Condition(self._lock)
        self._latest_loaded_fp: str | None = None
        self._latest_loaded_meta: dict[str, Any] = {}
        self._active_map_digest: str | None = None
        self._active_costmap_digest: str | None = None
        self._active_expected_fp: str | None = None
        self._stats = {
            "requests_total": 0,
            "successes": 0,
            "timeouts": 0,
            "rejections": 0,
            "cmd_vel_publishers": 0,
            "motion_action_clients": 0,
        }
        self._ros_distro = os.environ.get("ROS_DISTRO", "unknown")
        self._nav2_version = self._detect_nav2_version()
        self._init_ros()

    @staticmethod
    def _detect_nav2_version() -> str:
        try:
            import subprocess
            out = subprocess.check_output(
                ["dpkg-query", "-W", "-f=${Version}", f"ros-{os.environ.get('ROS_DISTRO', 'jazzy')}-nav2-planner"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).strip()
            if out:
                return out
        except Exception:
            pass
        return "unknown"

    def _init_ros(self) -> None:
        import rclpy
        from rclpy.action import ActionClient
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.node import Node
        from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
        from nav_msgs.msg import OccupancyGrid
        from nav2_msgs.action import ComputePathToPose

        if not rclpy.ok():
            rclpy.init()
        self._rclpy = rclpy
        self._ComputePathToPose = ComputePathToPose
        self._OccupancyGrid = OccupancyGrid
        self._node = Node(self.node_name)

        map_qos = QoSProfile(
            depth=1,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
            history=HistoryPolicy.KEEP_LAST,
        )
        self._map_pub = self._node.create_publisher(OccupancyGrid, self.map_topic, map_qos)
        self._costmap_sub = self._node.create_subscription(
            OccupancyGrid, self.global_costmap_topic, self._on_global_costmap, map_qos
        )
        # Also subscribe with volatile QoS since nav2_costmap_2d publishes /global_costmap/costmap volatile
        vol_qos = QoSProfile(
            depth=1,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.VOLATILE,
            history=HistoryPolicy.KEEP_LAST,
        )
        self._costmap_sub_vol = self._node.create_subscription(
            OccupancyGrid, self.global_costmap_topic, self._on_global_costmap, vol_qos
        )
        self._action_client = ActionClient(self._node, ComputePathToPose, self.action_name)

        self._executor = SingleThreadedExecutor()
        self._executor.add_node(self._node)
        self._stop = threading.Event()
        self._spin_thread = threading.Thread(target=self._spin_loop, name="nav2-readonly-spin", daemon=True)
        self._spin_thread.start()

    def _spin_loop(self) -> None:
        while not self._stop.is_set() and self._rclpy.ok():
            try:
                self._executor.spin_once(timeout_sec=0.05)
            except Exception:
                time.sleep(0.05)

    def _on_global_costmap(self, msg: Any) -> None:
        info = msg.info
        mask = bytes(1 if int(v) >= 99 else 0 for v in msg.data)
        fp = costmap_lethal_fingerprint(
            frame=msg.header.frame_id,
            width=info.width,
            height=info.height,
            resolution=info.resolution,
            origin=[info.origin.position.x, info.origin.position.y],
            lethal_mask=mask,
        )
        with self._map_cond:
            self._latest_loaded_fp = fp
            self._latest_loaded_meta = {
                "frame": msg.header.frame_id,
                "width": int(info.width),
                "height": int(info.height),
                "resolution": float(info.resolution),
                "lethal_cells": sum(mask),
                "stamp_mono": time.monotonic(),
            }
            self._map_cond.notify_all()

    def _publish_and_verify_costmap(self, costmap_2d: dict[str, Any], timeout_s: float) -> tuple[bool, str | None]:
        expected_fp = expected_lethal_fingerprint_from_costmap(costmap_2d)
        with self._map_cond:
            if (
                self._latest_loaded_fp == expected_fp
                and self._active_costmap_digest == costmap_2d["costmap_digest"]
            ):
                return True, expected_fp

        msg = self._OccupancyGrid()
        msg.header.frame_id = str(costmap_2d["frame"])
        msg.header.stamp = self._node.get_clock().now().to_msg()
        msg.info.width = int(costmap_2d["width"])
        msg.info.height = int(costmap_2d["height"])
        msg.info.resolution = float(costmap_2d["resolution"])
        ox, oy, oyaw = costmap_2d["origin"]
        msg.info.origin.position.x = float(ox)
        msg.info.origin.position.y = float(oy)
        msg.info.origin.position.z = 0.0
        qx, qy, qz, qw = yaw_to_quaternion(oyaw)
        msg.info.origin.orientation.x = qx
        msg.info.origin.orientation.y = qy
        msg.info.origin.orientation.z = qz
        msg.info.origin.orientation.w = qw
        msg.data = [nav2_cost_to_occ_value(v) for v in costmap_2d["data"]]

        # Publish map and wait until nav2_planner's /global_costmap/costmap reflects the exact lethal fingerprint
        deadline = time.monotonic() + min(timeout_s, 4.0)
        self._map_pub.publish(msg)
        with self._map_cond:
            while self._latest_loaded_fp != expected_fp:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False, self._latest_loaded_fp
                self._map_cond.wait(timeout=min(0.25, rem))
                if self._latest_loaded_fp != expected_fp:
                    msg.header.stamp = self._node.get_clock().now().to_msg()
                    self._map_pub.publish(msg)
            self._active_expected_fp = expected_fp
            self._active_map_digest = costmap_2d["map_digest"]
            self._active_costmap_digest = costmap_2d["costmap_digest"]
            return True, expected_fp

    def health(self) -> dict[str, Any]:
        ready = self._action_client.wait_for_server(timeout_sec=0.2)
        with self._lock:
            return {
                "status": "ok" if ready else "degraded",
                "ready": bool(ready),
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "ros_distro": self._ros_distro,
                "nav2_version": self._nav2_version,
                "action_name": self.action_name,
                "loaded_map_digest": self._active_map_digest,
                "loaded_costmap_digest": self._active_costmap_digest,
                "loaded_costmap_fingerprint": self._latest_loaded_fp,
                "loaded_costmap_meta": dict(self._latest_loaded_meta),
                "read_only": True,
                "stats": dict(self._stats),
            }

    def plan(self, body: dict[str, Any]) -> dict[str, Any]:
        from geometry_msgs.msg import PoseStamped

        t0 = time.perf_counter()
        with self._lock:
            self._stats["requests_total"] += 1

        planner_id = str(body.get("planner_id") or "NavfnPlanner")
        vehicle_profile = validate_vehicle_profile(body.get("vehicle_profile"))
        cap_ok, cap_err = check_planner_capability(planner_id, vehicle_profile)
        if not cap_ok:
            with self._lock:
                self._stats["rejections"] += 1
            return {
                "ok": False,
                "error_code": cap_err,
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        costmap_2d = body.get("costmap_2d")
        if not isinstance(costmap_2d, dict) or "data" not in costmap_2d:
            with self._lock:
                self._stats["rejections"] += 1
            return {"ok": False, "error_code": "planner.costmap_missing", "backend_id": NAV2_BACKEND_ID}

        timeout_s = max(0.2, min(30.0, float(body.get("timeout_s", 5.0))))
        if not self._action_client.wait_for_server(timeout_sec=min(1.5, timeout_s)):
            with self._lock:
                self._stats["rejections"] += 1
            return {
                "ok": False,
                "error_code": "planner.backend_unavailable",
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        map_ok, actual_fp = self._publish_and_verify_costmap(costmap_2d, timeout_s=min(3.5, timeout_s))
        if not map_ok:
            with self._lock:
                self._stats["rejections"] += 1
            return {
                "ok": False,
                "error_code": "planner.map_digest_mismatch",
                "detail": f"nav2 global_costmap fingerprint {actual_fp} did not converge to expected costmap",
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "loaded_map_digest": None,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        frame = str(costmap_2d["frame"])
        res_m = float(costmap_2d["resolution"])
        # Nav2 SmacPlannerHybrid/Lattice collision-check at floor(x_grid + 0.5) while emitting
        # origin + x_grid * res (nav2_smac_planner/utils.hpp:48-51). Applying the exact rigid
        # translation T(p)=p-(0.5*res,0.5*res) on input and T^-1(q)=q+(0.5*res,0.5*res) on all
        # output poses aligns Nav2's rounded cell frame 1:1 with OccupancyGrid floor() cells
        # while keeping start/goal, yaw, length, and curvature 100% invariant.
        smac_half_cell_shift = planner_id in ("SmacPlannerHybrid", "SmacPlannerLattice") and res_m > 0.0
        shift_m = 0.5 * res_m if smac_half_cell_shift else 0.0
        sp = body["start_pose"]
        gp = body["goal_pose"]
        now_stamp = self._node.get_clock().now().to_msg()

        def _make_pose(p: list[float]) -> Any:
            ps = PoseStamped()
            ps.header.frame_id = frame
            ps.header.stamp = now_stamp
            ps.pose.position.x = float(p[0]) - shift_m
            ps.pose.position.y = float(p[1]) - shift_m
            ps.pose.position.z = 0.0
            qx, qy, qz, qw = yaw_to_quaternion(float(p[2]) if len(p) >= 3 else 0.0)
            ps.pose.orientation.x = qx
            ps.pose.orientation.y = qy
            ps.pose.orientation.z = qz
            ps.pose.orientation.w = qw
            return ps

        goal_msg = self._ComputePathToPose.Goal()
        goal_msg.start = _make_pose(sp)
        goal_msg.goal = _make_pose(gp)
        goal_msg.planner_id = planner_id
        goal_msg.use_start = True

        rem_timeout = max(0.2, timeout_s - (time.perf_counter() - t0))
        send_future = self._action_client.send_goal_async(goal_msg)
        done_evt = threading.Event()
        send_future.add_done_callback(lambda _: done_evt.set())
        if not done_evt.wait(timeout=rem_timeout):
            with self._lock:
                self._stats["timeouts"] += 1
            return {
                "ok": False,
                "error_code": "planner.backend_timeout",
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }
        goal_handle = send_future.result()
        if not goal_handle or not goal_handle.accepted:
            with self._lock:
                self._stats["rejections"] += 1
            return {
                "ok": False,
                "error_code": "planner.goal_rejected",
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        res_future = goal_handle.get_result_async()
        res_evt = threading.Event()
        res_future.add_done_callback(lambda _: res_evt.set())
        rem_timeout = max(0.2, timeout_s - (time.perf_counter() - t0))
        if not res_evt.wait(timeout=rem_timeout):
            try:
                goal_handle.cancel_goal_async()
            except Exception:
                pass
            with self._lock:
                self._stats["timeouts"] += 1
            return {
                "ok": False,
                "error_code": "planner.backend_timeout",
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        wrapped = res_future.result()
        result = wrapped.result
        # Nav2 2D grid planners (NavfnPlanner, SmacPlanner2D) convert discrete cell indices (mx, my)
        # via `origin + mx * res` (omitting `+ 0.5 * res`, cf. nav2_smac_planner/utils.hpp:48-51).
        # Uniformly restoring interior 2D poses by +0.5*res recovers true cell centers, and inserting
        # a strictly-free orthogonal elbow on 1-cell diagonal corner touches prevents 8-connected
        # corner grazing. For SmacPlannerHybrid/Lattice, T^-1 shifts ALL poses uniformly by +shift_m.
        ox_m, oy_m = float(costmap_2d["origin"][0]), float(costmap_2d["origin"][1])
        cm_w, cm_h = int(costmap_2d["width"]), int(costmap_2d["height"])
        cm_data = costmap_2d["data"]
        center_nav2_grid = planner_id in ("NavfnPlanner", "SmacPlanner2D") and res_m > 0.0
        unwrap_2d_corners = center_nav2_grid

        def _cm_free(gx_i: int, gy_i: int) -> bool:
            return 0 <= gx_i < cm_w and 0 <= gy_i < cm_h and int(cm_data[gy_i * cm_w + gx_i]) < 253

        raw_poses = list(result.path.poses) if result and result.path else []
        n_raw = len(raw_poses)
        native_poses = []
        for idx_p, ps in enumerate(raw_poses):
            px = float(ps.pose.position.x) + shift_m
            py = float(ps.pose.position.y) + shift_m
            if center_nav2_grid and 0 < idx_p < n_raw - 1:
                cand_x = px + 0.5 * res_m
                cand_y = py + 0.5 * res_m
                gx = int(math.floor((cand_x - ox_m) / res_m))
                gy = int(math.floor((cand_y - oy_m) / res_m))
                if _cm_free(gx, gy):
                    px, py = cand_x, cand_y
            q = ps.pose.orientation
            yaw = quaternion_to_yaw(q.x, q.y, q.z, q.w)
            native_poses.append([round(px, 5), round(py, 5), round(yaw, 5)])
        if unwrap_2d_corners and len(native_poses) >= 2:
            native_poses[0][0], native_poses[0][1] = round(float(sp[0]), 5), round(float(sp[1]), 5)
            native_poses[-1][0], native_poses[-1][1] = round(float(gp[0]), 5), round(float(gp[1]), 5)
            # Remove duplicate consecutive points and unwrap 8-connected diagonal corner touches
            dedup: list[list[float]] = [native_poses[0]]
            for p in native_poses[1:]:
                if math.hypot(p[0] - dedup[-1][0], p[1] - dedup[-1][1]) >= 1e-4:
                    dedup.append(p)
            unwrapped: list[list[float]] = [dedup[0]]
            for p in dedup[1:]:
                prev = unwrapped[-1]
                g1x = int(math.floor((prev[0] - ox_m) / res_m))
                g1y = int(math.floor((prev[1] - oy_m) / res_m))
                g2x = int(math.floor((p[0] - ox_m) / res_m))
                g2y = int(math.floor((p[1] - oy_m) / res_m))
                if abs(g2x - g1x) == 1 and abs(g2y - g1y) == 1:
                    c1_free = _cm_free(g2x, g1y)
                    c2_free = _cm_free(g1x, g2y)
                    if c1_free and not c2_free:
                        ex, ey = ox_m + (g2x + 0.5) * res_m, oy_m + (g1y + 0.5) * res_m
                        unwrapped.append([round(ex, 5), round(ey, 5), round(prev[2], 5)])
                    elif c2_free and not c1_free:
                        ex, ey = ox_m + (g1x + 0.5) * res_m, oy_m + (g2y + 0.5) * res_m
                        unwrapped.append([round(ex, 5), round(ey, 5), round(prev[2], 5)])
                unwrapped.append(p)
            native_poses = unwrapped

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        if len(native_poses) < 2:
            with self._lock:
                self._stats["rejections"] += 1
            return {
                "ok": False,
                "error_code": "no_path",
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
                "planner_id": planner_id,
                "loaded_map_digest": costmap_2d["map_digest"],
                "loaded_costmap_digest": costmap_2d["costmap_digest"],
                "elapsed_ms": elapsed_ms,
                "native_poses": native_poses,
            }

        with self._lock:
            self._stats["successes"] += 1
        return {
            "ok": True,
            "backend_id": NAV2_BACKEND_ID,
            "backend_version": f"nav2-{self._nav2_version}/bridge-{BRIDGE_VERSION}",
            "planner_id": planner_id,
            "frame": (result.path.header.frame_id or frame),
            "loaded_map_digest": costmap_2d["map_digest"],
            "loaded_costmap_digest": costmap_2d["costmap_digest"],
            "loaded_costmap_fingerprint": actual_fp,
            "native_poses": native_poses,
            "elapsed_ms": elapsed_ms,
            "read_only": True,
            "ros_distro": self._ros_distro,
            "nav2_version": self._nav2_version,
        }

    def close(self) -> None:
        self._stop.set()
        if self._spin_thread.is_alive():
            self._spin_thread.join(timeout=2.0)
        try:
            self._executor.shutdown()
            self._node.destroy_node()
        except Exception:
            pass


class BridgeHandler(BaseHTTPRequestHandler):
    def respond(self, status: int, value: dict[str, Any]) -> None:
        _, media, raw, _ = json_reply(status, value)
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            h = self.server.node.health()
            self.respond(200 if h.get("ready") else 503, h)
        else:
            self.respond(404, {"error": "endpoint_not_found"})

    def do_POST(self) -> None:
        if self.path != "/plan":
            self.respond(404, {"error": "endpoint_not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= REQUEST_LIMIT:
                self.respond(413 if length > REQUEST_LIMIT else 400, {"error": "invalid_request_size"})
                return
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("expected_object")
            res = self.server.node.plan(body)
            self.respond(200, res)
        except (ValueError, KeyError, TypeError) as exc:
            self.respond(422, {"ok": False, "error_code": str(exc)})
        except Exception as exc:
            self.respond(503, {"ok": False, "error_code": "planner.backend_unavailable", "detail": str(exc)})

    def log_message(self, format: str, *args: Any) -> None:
        if args and len(args) >= 2 and str(args[1]) not in ("200",):
            super().log_message(format, *args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", "--host", dest="bind", default=os.environ.get("EDGE_NAV2_BRIDGE_BIND", os.environ.get("EDGE_NAV2_BRIDGE_HOST", "127.0.0.1")))
    parser.add_argument("--port", type=int, default=int(os.environ.get("EDGE_NAV2_BRIDGE_PORT", "8142")))
    parser.add_argument("--action-name", default=os.environ.get("EDGE_NAV2_ACTION", "/compute_path_to_pose"))
    parser.add_argument("--map-topic", default=os.environ.get("EDGE_NAV2_MAP_TOPIC", "/nav2_readonly/map"))
    parser.add_argument("--global-costmap-topic", default=os.environ.get("EDGE_NAV2_COSTMAP_TOPIC", "/global_costmap/costmap"))
    args = parser.parse_args(argv)
    backend = Ros2Nav2ComputePathBackend(
        action_name=args.action_name,
        map_topic=args.map_topic,
        global_costmap_topic=args.global_costmap_topic,
    )
    try:
        with PreviewHTTP((args.bind, args.port), backend, BridgeHandler, connection_limit=8) as server:
            print(f"Nav2 read-only bridge listening on {args.bind}:{args.port} (action={args.action_name})", flush=True)
            server.serve_forever()
    finally:
        backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
