"""Hardware perimeter LaserScan producer for attended LingAo autonomous calibration.

Fuses front MID-360, rear MID-360, and D435 depth into a directional ``fixture_clearance``
LaserScan while marking any hemisphere lacking a fresh active sensor as ``NaN`` (unobserved).
Pure helper functions keep zero top-level ``rclpy`` imports.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import time

from perception.slam_gnss_bridge import (
    extract_cloud_message_xyz,
    fuse_asymmetric_lidars_to_scan,
    merge_scan_ranges,
    project_depth_image_to_scan,
)


def build_directional_perimeter_ranges(
    front_pts,
    rear_pts,
    depth_scan,
    *,
    front_fresh: bool,
    rear_fresh: bool,
    depth_fresh: bool,
    num_bins: int = 360,
    range_max: float = 12.0,
) -> list[float]:
    """Compute directional 360-deg LaserScan ranges, emitting NaN in unobserved hemispheres."""
    layers: list[list[float]] = []
    f_active = front_pts if front_fresh else []
    r_active = rear_pts if rear_fresh else []
    if f_active or r_active:
        layers.append(
            fuse_asymmetric_lidars_to_scan(
                f_active,
                r_active,
                scan_origin_x_m=0.0,
                num_bins=num_bins,
                range_max=range_max,
                min_obstacle_z_m=0.11,
                self_box_xy_m=(0.34, 0.24),
                front_observed=bool(f_active),
                rear_observed=bool(r_active),
            )
        )
    if depth_fresh and depth_scan:
        layers.append(depth_scan)
    if not layers:
        return [math.nan] * num_bins
    return merge_scan_ranges(*layers, range_max=range_max)


def main() -> None:
    import rclpy
    from rclpy.qos import qos_profile_sensor_data
    from rosidl_runtime_py.utilities import get_message
    from sensor_msgs.msg import Image, LaserScan, PointCloud2

    profile_path = Path(os.environ["EDGE_CALIBRATION_PROFILE"])
    profile = json.loads(profile_path.read_bytes())
    cap_nav = profile.get("capture_navigation") or {}
    scan_topic = cap_nav.get("perimeter_scan_topic", "/fixed/perimeter_scan")
    depth_topic = cap_nav.get("front_depth_topic", "/camera/camera/aligned_depth_to_color/image_raw")
    lidars = {row["id"]: row for row in profile.get("lidars", []) if isinstance(row, dict) and "id" in row}
    front_cfg = lidars.get("front")
    rear_cfg = lidars.get("rear")
    rear_topic = (rear_cfg or {}).get("topic") or cap_nav.get("rear_lidar_topic", "/livox/lidar_192_168_123_211")
    rear_msg_type = (rear_cfg or {}).get("message_type") or cap_nav.get("rear_lidar_message_type", "sensor_msgs/msg/PointCloud2")
    range_max = float(cap_nav.get("perimeter_range_m", 12.0))
    num_bins = 360

    rclpy.init()
    node = rclpy.create_node("edge_lingao_perimeter_bridge")
    pub = node.create_publisher(LaserScan, scan_topic, qos_profile_sensor_data)
    state = {
        "front_pts": [], "front_mono": 0.0,
        "rear_pts": [], "rear_mono": 0.0,
        "depth_scan": [], "depth_mono": 0.0,
    }

    def subscribe_cloud(topic, msg_type_str, prefix):
        msg_cls = PointCloud2 if msg_type_str == "sensor_msgs/msg/PointCloud2" else get_message(msg_type_str)
        def _cb(msg):
            pts = extract_cloud_message_xyz(msg)
            if pts:
                state[f"{prefix}_pts"] = pts
                state[f"{prefix}_mono"] = time.monotonic()
        node.create_subscription(msg_cls, topic, _cb, qos_profile_sensor_data)

    if front_cfg and front_cfg.get("topic"):
        subscribe_cloud(front_cfg["topic"], front_cfg.get("message_type", "sensor_msgs/msg/PointCloud2"), "front")
    if rear_topic:
        try:
            subscribe_cloud(rear_topic, rear_msg_type, "rear")
        except Exception:
            pass
    if depth_topic:
        def _on_depth(msg: Image):
            scans, _ = project_depth_image_to_scan(
                msg.data,
                width=int(msg.width),
                height=int(msg.height),
                step=int(msg.step),
                encoding=str(msg.encoding),
                scan_origin_x_m=0.0,
                num_bins=num_bins,
                range_max=range_max,
            )
            if any(not math.isnan(v) for v in scans):
                state["depth_scan"] = scans
                state["depth_mono"] = time.monotonic()
        node.create_subscription(Image, depth_topic, _on_depth, qos_profile_sensor_data)

    def _tick():
        mono = time.monotonic()
        front_fresh = state["front_mono"] > 0 and (mono - state["front_mono"]) <= 1.0
        rear_fresh = state["rear_mono"] > 0 and (mono - state["rear_mono"]) <= 1.0
        depth_fresh = state["depth_mono"] > 0 and (mono - state["depth_mono"]) <= 1.0
        if not (front_fresh or rear_fresh or depth_fresh):
            return
        ranges = build_directional_perimeter_ranges(
            state["front_pts"],
            state["rear_pts"],
            state["depth_scan"],
            front_fresh=front_fresh,
            rear_fresh=rear_fresh,
            depth_fresh=depth_fresh,
            num_bins=num_bins,
            range_max=range_max,
        )
        now_ns = node.get_clock().now().nanoseconds
        out = LaserScan()
        out.header.stamp.sec = int(now_ns // 1_000_000_000)
        out.header.stamp.nanosec = int(now_ns % 1_000_000_000)
        out.header.frame_id = "fixture_clearance"
        out.angle_min = -math.pi
        out.angle_max = math.pi - (2.0 * math.pi / num_bins)
        out.angle_increment = (2.0 * math.pi) / num_bins
        out.range_min = 0.12
        out.range_max = range_max
        out.ranges = [float(v) for v in ranges]
        pub.publish(out)

    node.create_timer(1.0 / 15.0, _tick)
    try:
        rclpy.spin(node)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
