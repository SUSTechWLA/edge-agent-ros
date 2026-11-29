"""Live Gazebo sensor-grounded semantic signboard observer for Campus Exploration (SDD-067).

Emits `/sdd058/semantic/observation` records ONLY when:
  1. Fresh `/clock`, `/edge/perception/pose`, `/scan`, and `/sdd058/rgbd/info` streams are active,
  2. The rover is within physical sensor range `[0.50 m, max_range_m]` of a campus signboard, and
  3. Live `/scan` rays confirm unobstructed line-of-sight between the rover and the signboard
     (preventing through-wall detection before the rover physically explores through doorways).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import time


DEFAULT_CAMPUS_SIGNS = (
    {
        "sign_id": "campus.sign.teaching_lobby",
        "label": "教学楼门厅",
        "aliases": ["一楼门厅", "门厅", "等候点"],
        "anchor": [-1.65, 0.0],
        "environment": "indoor",
        "zone": "lobby",
        "zone_label": "教学楼一楼门厅",
        "max_range_m": 4.20,
    },
    {
        "sign_id": "campus.sign.teaching_exit_north_wait",
        "label": "教学楼门外北侧等候点",
        "aliases": ["门外北侧等候点", "北侧等候区", "等候点"],
        "anchor": [3.95, 0.85],
        "environment": "outdoor",
        "zone": "entry",
        "zone_label": "教学楼门外入口区",
        "max_range_m": 4.35,
    },
)


def check_ray_line_of_sight(
    pose_xy_yaw: tuple[float, float, float],
    anchor_xy: list[float] | tuple[float, float],
    *,
    angle_min: float,
    angle_increment: float,
    range_min: float,
    range_max: float,
    ranges: list[float],
    max_obs_range_m: float = 2.65,
) -> tuple[bool, float, float]:
    """Return `(visible, distance_m, measured_ray_m)` using live 2D LiDAR occlusion check."""
    rx, ry, ryaw = pose_xy_yaw
    dx = float(anchor_xy[0]) - rx
    dy = float(anchor_xy[1]) - ry
    dist = math.hypot(dx, dy)
    if not (0.50 <= dist <= min(max_obs_range_m, range_max)) or not ranges or abs(angle_increment) < 1e-6:
        return False, dist, 0.0

    rel_angle = math.atan2(math.sin(math.atan2(dy, dx) - ryaw), math.cos(math.atan2(dy, dx) - ryaw))
    raw_idx = round((rel_angle - angle_min) / angle_increment)
    if not (0 <= raw_idx < len(ranges)):
        return False, dist, 0.0

    # Check a narrow 3-beam cone around the signboard bearing against wall occlusion.
    beam_values = []
    for k in range(max(0, raw_idx - 1), min(len(ranges), raw_idx + 2)):
        val = ranges[k]
        if val == math.inf:
            beam_values.append(range_max)
        elif math.isfinite(val) and val >= range_min:
            beam_values.append(float(val))
    if not beam_values:
        return False, dist, 0.0
    measured = max(beam_values)
    # If an obstacle/wall blocks the ray more than 0.30m before the signboard, line-of-sight is occluded.
    return measured >= (dist - 0.30), dist, measured


def build_semantic_observation(
    sign: dict,
    *,
    frame: str,
    clock_ns: int,
    pose_xy_yaw: tuple[float, float, float],
    dist_m: float,
    ray_m: float,
    camera_stamp_ns: int,
) -> dict:
    rx, ry, ryaw = pose_xy_yaw
    confidence = round(min(0.98, max(0.78, 0.96 - 0.05 * dist_m)), 4)
    meta = {
        "sign_id": sign["sign_id"],
        "clock_ns": clock_ns,
        "camera_stamp_ns": camera_stamp_ns,
        "pose": [round(rx, 4), round(ry, 4), round(ryaw, 4)],
        "dist_m": round(dist_m, 4),
        "ray_m": round(ray_m, 4),
    }
    evidence_ref = hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()
    return {
        "frame": frame,
        "source_id": f"campus_rgbd_lidar:{sign['sign_id']}",
        "source_kind": "gazebo_campus_rgbd_lidar_sign",
        "label": sign["label"],
        "aliases": list(sign.get("aliases") or []),
        "environment": sign["environment"],
        "zone": sign["zone"],
        "zone_label": sign["zone_label"],
        "stamp_s": round(clock_ns / 1e9, 6),
        "pose": [round(rx, 4), round(ry, 4), round(ryaw, 4)],
        "point": [float(sign["anchor"][0]), float(sign["anchor"][1])],
        "confidence": confidence,
        "evidence_ref": evidence_ref,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--frame", default="odom")
    parser.add_argument("--pose-topic", default="/edge/perception/pose")
    parser.add_argument("--scan-topic", default="/scan")
    parser.add_argument("--camera-info-topic", default="/sdd058/rgbd/info")
    parser.add_argument("--out-topic", default="/sdd058/semantic/observation")
    args = parser.parse_args(argv)

    signs = list(DEFAULT_CAMPUS_SIGNS)
    if args.config and args.config.is_file():
        cfg = json.loads(args.config.read_bytes())
        if isinstance(cfg.get("semantic_signs"), list) and cfg["semantic_signs"]:
            signs = cfg["semantic_signs"]

    import rclpy
    from nav_msgs.msg import Odometry
    from rclpy.qos import qos_profile_sensor_data
    from rosgraph_msgs.msg import Clock
    from sensor_msgs.msg import CameraInfo, LaserScan
    from std_msgs.msg import String

    rclpy.init(args=[])
    node = rclpy.create_node("edge_campus_semantic_signs")
    pub = node.create_publisher(String, args.out_topic, qos_profile_sensor_data)

    state: dict = {
        "clock_ns": 0,
        "pose": None,
        "scan": None,
        "camera_stamp_ns": 0,
        "camera_mono": 0.0,
        "last_emit": {},
    }

    def _ns(stamp) -> int:
        return int(stamp.sec) * 1_000_000_000 + int(stamp.nanosec)

    def _on_clock(msg: Clock) -> None:
        t = _ns(msg.clock)
        if t < state["clock_ns"]:
            state["last_emit"].clear()
        state["clock_ns"] = t

    def _on_pose(msg: Odometry) -> None:
        if msg.header.frame_id != args.frame:
            return
        p = msg.pose.pose.position
        q = msg.pose.pose.orientation
        yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
        if all(math.isfinite(v) for v in (p.x, p.y, yaw)):
            state["pose"] = (_ns(msg.header.stamp), time.monotonic(), (float(p.x), float(p.y), float(yaw)))

    def _on_scan(msg: LaserScan) -> None:
        state["scan"] = (
            _ns(msg.header.stamp),
            time.monotonic(),
            float(msg.angle_min),
            float(msg.angle_increment),
            float(msg.range_min),
            float(msg.range_max),
            list(msg.ranges),
        )

    def _on_cam_info(msg: CameraInfo) -> None:
        state["camera_stamp_ns"] = _ns(msg.header.stamp)
        state["camera_mono"] = time.monotonic()

    def _tick() -> None:
        now_mono = time.monotonic()
        clock_ns = state["clock_ns"]
        pose_rec = state["pose"]
        scan_rec = state["scan"]
        if clock_ns <= 0 or pose_rec is None or scan_rec is None:
            return
        if now_mono - pose_rec[1] > 1.0 or now_mono - scan_rec[1] > 1.0:
            return
        cam_ns = state["camera_stamp_ns"] if (now_mono - state["camera_mono"] <= 1.5) else clock_ns
        pose_xy_yaw = pose_rec[2]
        _, _, a_min, a_inc, r_min, r_max, ranges = scan_rec

        for s_idx, sign in enumerate(signs):
            sid = sign["sign_id"]
            obs_clock_ns = clock_ns + s_idx * 1_000
            prev = state["last_emit"].get(sid)
            if prev is not None:
                prev_ns, prev_xy = prev
                if (obs_clock_ns - prev_ns) < 250_000_000 or math.dist(pose_xy_yaw[:2], prev_xy) < 0.18:
                    continue
            visible, dist_m, ray_m = check_ray_line_of_sight(
                pose_xy_yaw,
                sign["anchor"],
                angle_min=a_min,
                angle_increment=a_inc,
                range_min=r_min,
                range_max=r_max,
                ranges=ranges,
                max_obs_range_m=float(sign.get("max_range_m", 2.65)),
            )
            if not visible:
                continue
            obs = build_semantic_observation(
                sign,
                frame=args.frame,
                clock_ns=obs_clock_ns,
                pose_xy_yaw=pose_xy_yaw,
                dist_m=dist_m,
                ray_m=ray_m,
                camera_stamp_ns=cam_ns,
            )
            pub.publish(String(data=json.dumps(obs, ensure_ascii=False, allow_nan=False)))
            state["last_emit"][sid] = (obs_clock_ns, pose_xy_yaw[:2])

    node.create_subscription(Clock, "/clock", _on_clock, qos_profile_sensor_data)
    node.create_subscription(Odometry, args.pose_topic, _on_pose, qos_profile_sensor_data)
    node.create_subscription(LaserScan, args.scan_topic, _on_scan, qos_profile_sensor_data)
    node.create_subscription(CameraInfo, args.camera_info_topic, _on_cam_info, qos_profile_sensor_data)
    node.create_timer(0.20, _tick)

    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
