"""ROS 2 runtime node for LingAoWheeledAdapter (`edge_adapter_wheeled`)."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import signal
import time

from ros_adapter.contract import ActuationCommand, BodyAuthorityWire, SafeHoldState, TelemetrySample
from ros_adapter import guarded_survey
from ros_adapter.edge_adapter_wheeled.adapter import DEFAULT_MANIFEST_PATH, LingAoWheeledAdapter


def run_ros_node(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--mode", default="campus_autonomy")
    parser.add_argument("--passive-monitor", action="store_true",
                        help="Observe existing safe command stream without publishing motor Twist")
    parser.add_argument("--body-runtime", action="store_true",
                        help="Accept BodyAuthority v1 string commands on --body-cmd-topic")
    parser.add_argument("--guarded-survey", action="store_true",
                        help="Publish only leased proposals to the commissioned native survey guard")
    parser.add_argument("--raw-cmd-topic", default=None)
    parser.add_argument("--safe-cmd-topic", default=None)
    parser.add_argument("--odom-topic", default=None)
    parser.add_argument("--scan-topic", default=None)
    parser.add_argument("--stop-topic", default=None)
    parser.add_argument("--body-cmd-topic", default=None)
    parser.add_argument("--body-state-topic", default=None)
    parser.add_argument("--status-topic", default=None)
    args = parser.parse_args(argv)
    if args.guarded_survey and (not args.body_runtime or args.mode != "attended_survey" or args.passive_monitor
                                or args.raw_cmd_topic or args.safe_cmd_topic or args.body_cmd_topic
                                or args.body_state_topic or args.stop_topic not in (None, "/stop_cmd_vel")):
        parser.error("guarded survey requires attended_survey, body-runtime and commissioned endpoints")
    if not args.passive_monitor and args.safe_cmd_topic == "/cmd_vel_safe":
        parser.error("only the native HMI owns /cmd_vel_safe")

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
    from rclpy.signals import SignalHandlerOptions
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String

    stopping = False

    def _handle_sig(_sig, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    # Keep the context alive for the final zero or native stop on SIGTERM.
    rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)
    node = rclpy.create_node("edge_adapter_wheeled")
    safe_pub = None if args.passive_monitor or args.guarded_survey else node.create_publisher(Twist, safe_cmd_topic, 10)
    proposal_pub = native_stop = None
    guard_at = float("-inf")
    guard_state = ""
    saw_estop = False
    if args.guarded_survey:
        proposal_pub = node.create_publisher(String, guarded_survey.PROPOSAL, 1)
        native_stop = node.create_publisher(String, stop_topic, 10)
        adapter.latch_emergency_stop("survey_startup")
    body_state_pub = node.create_publisher(String, body_state_topic, 10)
    status_pub = node.create_publisher(String, status_topic, 10)

    latest_forward_range: list[float | None] = [None]
    last_passive_odom_s: list[float] = [0.0]
    last_passive_scan_s: list[float] = [0.0]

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
        if args.passive_monitor:
            now_s = time.monotonic()
            if (now_s - last_passive_scan_s[0]) < 0.08:
                return
            last_passive_scan_s[0] = now_s
        fwd = [
            float(r)
            for idx, r in enumerate(msg.ranges)
            if abs(msg.angle_min + idx * msg.angle_increment) <= 0.32
            and math.isfinite(r)
            and max(0.02, msg.range_min) <= r < msg.range_max
        ]
        latest_forward_range[0] = min(fwd) if fwd else None

    def _on_odom(msg: Odometry) -> None:
        now_m = time.monotonic()
        if args.passive_monitor and (now_m - last_passive_odom_s[0]) < 0.08:
            return
        last_passive_odom_s[0] = now_m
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
                monotonic_s=now_m,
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
        elif val == "reset_stop" and not args.guarded_survey:
            adapter.fsm.clear_estop_latch()

    def _on_guard(msg: String) -> None:
        nonlocal guard_at, guard_state, saw_estop
        if not guarded_survey.only_endpoint(node, guarded_survey.GUARD_STATE, "lingao_cal_body_arbiter"):
            return
        guard_at, guard_state = time.monotonic(), msg.data
        if guard_state == "estop":
            saw_estop = True
            adapter.latch_emergency_stop("native_estop")
        elif guard_state == "ready" and saw_estop:
            # Survey guard only publishes ready after the same-task witnessed recovery.
            adapter.fsm.clear_estop_latch()
            saw_estop = False

    def _survey_trip(reason):
        if adapter.fsm.state != SafeHoldState.ESTOP_LATCHED:
            adapter.latch_emergency_stop(reason)
            native_stop.publish(String(data="stop"))
            proposal_pub.publish(String(data=""))

    def _on_body_cmd(msg: String) -> None:
        if args.guarded_survey:
            if (time.monotonic() - guard_at > .35 or guard_state not in ("ready", "blocked")
                    or not guarded_survey.only_endpoint(node, body_cmd_topic, "edge_gateway")):
                if adapter.fsm.state == SafeHoldState.LEASE_HELD:
                    _survey_trip("guard_or_gateway_unavailable")
                return
            if adapter.fsm.state == SafeHoldState.ESTOP_LATCHED:
                return
        try:
            checked = adapter.handle_body_wire_command(msg.data, now_s=time.monotonic())
        except (ValueError, RuntimeError):
            adapter.rejected_commands += 1
            _publish_twist(0.0, 0.0)
            if args.guarded_survey:
                _survey_trip("invalid_body_command")
            return
        if args.guarded_survey:
            wire = ""
            if checked.admitted:
                p = BodyAuthorityWire.parse_command(msg.data)
                if p["verb"] == "drive":
                    wire = " ".join(msg.data.split()[:6] + [str(checked.linear_x_mps), str(checked.angular_z_radps)])
            proposal_pub.publish(String(data=wire))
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
    if args.guarded_survey:
        node.create_subscription(String, guarded_survey.GUARD_STATE, _on_guard, 1)

    last_state_pub = 0.0
    last_status_pub = 0.0
    spin_timeout_s = 0.05 if args.passive_monitor else 0.01
    try:
        while rclpy.ok() and not stopping:
            rclpy.spin_once(node, timeout_sec=spin_timeout_s)
            now = time.monotonic()
            if args.guarded_survey and adapter.fsm.state == SafeHoldState.LEASE_HELD and now - guard_at > .35:
                _survey_trip("guard_heartbeat_timeout")
            hold = adapter.step_watchdog(now)
            if hold is not None:
                _publish_twist(0.0, 0.0)
                if args.guarded_survey:
                    _survey_trip("body_lease_timeout")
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
        if args.guarded_survey and adapter.fsm.state == SafeHoldState.LEASE_HELD:
            _survey_trip("adapter_shutdown")
        _publish_twist(0.0, 0.0)
        node.destroy_node()
        rclpy.try_shutdown()
    return 0
