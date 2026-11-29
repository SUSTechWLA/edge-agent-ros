"""ROS 2 runtime node for LingAoWheeledAdapter (`edge_adapter_wheeled`)."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import signal
import time

from ros_adapter.contract import ActuationCommand, SafeHoldState, TelemetrySample
from ros_adapter.edge_adapter_wheeled.adapter import DEFAULT_MANIFEST_PATH, LingAoWheeledAdapter


def run_ros_node(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--mode", default="campus_autonomy")
    parser.add_argument("--passive-monitor", action="store_true",
                        help="Observe existing safe command stream without publishing motor Twist")
    parser.add_argument("--body-runtime", action="store_true",
                        help="Accept BodyAuthority v1 string commands on --body-cmd-topic")
    parser.add_argument("--raw-cmd-topic", default=None)
    parser.add_argument("--safe-cmd-topic", default=None)
    parser.add_argument("--odom-topic", default=None)
    parser.add_argument("--scan-topic", default=None)
    parser.add_argument("--stop-topic", default=None)
    parser.add_argument("--body-cmd-topic", default=None)
    parser.add_argument("--body-state-topic", default=None)
    parser.add_argument("--status-topic", default=None)
    args = parser.parse_args(argv)

    adapter = LingAoWheeledAdapter.from_manifest_file(args.manifest, operating_mode=args.mode)
    ep = adapter.manifest["ros_endpoints"]
    raw_cmd_topic = args.raw_cmd_topic or ep["command"]
    safe_cmd_topic = args.safe_cmd_topic or ep["safe_command"]
    odom_topic = args.odom_topic or ep["odometry"]
    scan_topic = args.scan_topic or ep.get("scan", "/scan")
    stop_topic = args.stop_topic or ep["stop"]
    body_cmd_topic = args.body_cmd_topic or ep.get("body_command", "/edge/body/command")
    body_state_topic = args.body_state_topic or ep.get("body_state", "/edge/body/state")
    status_topic = args.status_topic or ep["status"]

    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String

    stopping = False

    def _handle_sig(_sig, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    rclpy.init(args=[])
    node = rclpy.create_node("edge_adapter_wheeled")
    safe_pub = None if args.passive_monitor else node.create_publisher(Twist, safe_cmd_topic, 10)
    body_state_pub = node.create_publisher(String, body_state_topic, 10)
    status_pub = node.create_publisher(String, status_topic, 10)

    latest_forward_range: list[float | None] = [None]

    def _publish_twist(vx: float, wz: float) -> None:
        if safe_pub is None:
            return
        out = Twist()
        out.linear.x = float(vx)
        out.angular.z = float(wz)
        safe_pub.publish(out)

    def _on_scan(msg: LaserScan) -> None:
        if not msg.ranges:
            return
        fwd = [
            float(r)
            for idx, r in enumerate(msg.ranges)
            if abs(msg.angle_min + idx * msg.angle_increment) <= 0.32
            and math.isfinite(r)
            and max(0.02, msg.range_min) <= r < msg.range_max
        ]
        latest_forward_range[0] = min(fwd) if fwd else None

    def _on_odom(msg: Odometry) -> None:
        p = msg.pose.pose.position
        q = msg.pose.pose.orientation
        t = msg.twist.twist
        yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
        stamp_ns = int(msg.header.stamp.sec) * 1_000_000_000 + int(msg.header.stamp.nanosec)
        if stamp_ns <= 0:
            stamp_ns = time.time_ns()
        adapter.record_telemetry(
            TelemetrySample(
                stamp_ns=stamp_ns,
                monotonic_s=time.monotonic(),
                x_m=float(p.x),
                y_m=float(p.y),
                z_m=float(p.z),
                yaw_rad=float(yaw),
                linear_speed_mps=float(t.linear.x),
                angular_speed_radps=float(t.angular.z),
                frame_id=msg.header.frame_id or "odom",
                child_frame_id=msg.child_frame_id or "base_link",
                min_perimeter_range_m=latest_forward_range[0],
            )
        )

    def _on_raw_twist(msg: Twist) -> None:
        checked = adapter.step_command(
            ActuationCommand(
                linear_x_mps=float(msg.linear.x),
                linear_y_mps=float(msg.linear.y),
                linear_z_mps=float(msg.linear.z),
                angular_z_radps=float(msg.angular.z),
                owner="edge_gateway",
                stamp_monotonic_s=time.monotonic(),
            )
        )
        if checked.admitted:
            _publish_twist(checked.linear_x_mps, checked.angular_z_radps)
        else:
            _publish_twist(0.0, 0.0)

    def _on_stop(msg: String) -> None:
        val = msg.data.strip().lower()
        if val == "stop":
            adapter.latch_emergency_stop("ros_stop_topic")
            _publish_twist(0.0, 0.0)
        elif val == "reset_stop":
            adapter.fsm.clear_estop_latch()

    def _on_body_cmd(msg: String) -> None:
        try:
            checked = adapter.handle_body_wire_command(msg.data, now_s=time.monotonic())
        except ValueError:
            adapter.rejected_commands += 1
            _publish_twist(0.0, 0.0)
            return
        if checked.admitted and adapter.fsm.state == SafeHoldState.LEASE_HELD:
            _publish_twist(checked.linear_x_mps, checked.angular_z_radps)
        else:
            _publish_twist(0.0, 0.0)

    node.create_subscription(LaserScan, scan_topic, _on_scan, qos_profile_sensor_data)
    node.create_subscription(Odometry, odom_topic, _on_odom, qos_profile_sensor_data)
    node.create_subscription(String, stop_topic, _on_stop, 10)
    if args.body_runtime:
        node.create_subscription(String, body_cmd_topic, _on_body_cmd, 10)
    else:
        node.create_subscription(Twist, raw_cmd_topic, _on_raw_twist, 10)

    last_state_pub = 0.0
    last_status_pub = 0.0
    try:
        while rclpy.ok() and not stopping:
            rclpy.spin_once(node, timeout_sec=0.01)
            now = time.monotonic()
            hold = adapter.step_watchdog(now)
            if hold is not None:
                _publish_twist(0.0, 0.0)
            if now - last_state_pub >= 0.08:
                last_state_pub = now
                body_state_pub.publish(String(data=adapter.fsm.body_wire_state()))
            if now - last_status_pub >= 0.25:
                last_status_pub = now
                snap = adapter.telemetry_snapshot()
                if adapter.commissioned_control_sha256:
                    snap["commissioned_control_sha256"] = adapter.commissioned_control_sha256
                status_pub.publish(String(data=json.dumps(snap, ensure_ascii=False, separators=(",", ":"))))
    finally:
        _publish_twist(0.0, 0.0)
        node.destroy_node()
        rclpy.try_shutdown()
    return 0
