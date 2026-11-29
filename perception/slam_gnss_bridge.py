"""SLAM-agnostic Odometry + single-antenna /rtk/gngga dual-frame bridge & dual-MID360 /scan fusion."""
from __future__ import annotations

import argparse
import json
import math
import struct
import time
from typing import Iterable, Optional

from edge_contracts.gnss_enu import (
    SE2Transform,
    SingleAntennaRtkAligner,
    enu_to_lla,
    format_gngga,
    parse_rtk_gngga_json,
    wrap_angle,
)

# Exact mount extrinsics measured on LingAo Vehicle-1 (lingao_mid360.urdf.xacro, relative to base_foot)
FRONT_MID360_EXTRINSIC = {
    "ip": "192.168.123.210",
    "frame": "front_mid360",
    "xyz_m": (0.215, 0.000, 0.200),
    "rpy_rad": (0.0, 0.6977, 0.0),  # +40 deg downward pitch
    "slam_eligible": True,
    "obstacle_only": False,
}
REAR_MID360_EXTRINSIC = {
    "ip": "192.168.123.211",
    "frame": "rear_mid360",
    "xyz_m": (-0.170, 0.110, 0.250),
    "rpy_rad": (0.0, 0.0, math.pi),  # 180 deg backward, zero overlap with front camera/lidar
    "slam_eligible": False,
    "obstacle_only": True,
    "extrinsic_margin_m": 0.05,
}


def unpack_pointcloud2_xyz(
    data: bytes | memoryview,
    *,
    point_step: int,
    fields: Iterable[tuple[str, int, int]],
    is_bigendian: bool = False,
    max_points: int = 6000,
) -> list[tuple[float, float, float]]:
    """Extract finite (x, y, z) float32 points from a ROS 2 PointCloud2 byte buffer."""
    offsets = {name: (offset, datatype) for name, offset, datatype in fields}
    if not {"x", "y", "z"} <= set(offsets) or point_step < 12:
        return []
    ox, tx = offsets["x"]
    oy, ty = offsets["y"]
    oz, tz = offsets["z"]
    if (tx, ty, tz) != (7, 7, 7):
        return []
    endian = ">" if is_bigendian else "<"
    total = len(data) // point_step
    if total <= 0:
        return []
    stride = max(1, total // max_points) * point_step
    buf = memoryview(data)
    points: list[tuple[float, float, float]] = []
    for base in range(0, len(buf) - point_step + 1, stride):
        x = struct.unpack_from(endian + "f", buf, base + ox)[0]
        y = struct.unpack_from(endian + "f", buf, base + oy)[0]
        z = struct.unpack_from(endian + "f", buf, base + oz)[0]
        if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
            points.append((x, y, z))
    return points


def extract_cloud_message_xyz(msg, *, max_points: int = 6000) -> list[tuple[float, float, float]]:
    """Extract (x, y, z) points from either sensor_msgs/PointCloud2 or livox_ros_driver2/CustomMsg."""
    if hasattr(msg, "points"):
        raw_pts = msg.points
        n = len(raw_pts)
        if n <= 0:
            return []
        step = max(1, n // max_points)
        out: list[tuple[float, float, float]] = []
        for idx in range(0, n, step):
            p = raw_pts[idx]
            x, y, z = float(p.x), float(p.y), float(p.z)
            if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                out.append((x, y, z))
        return out
    fields = [(f.name, int(f.offset), int(f.datatype)) for f in msg.fields]
    return unpack_pointcloud2_xyz(
        msg.data,
        point_step=int(msg.point_step),
        fields=fields,
        is_bigendian=bool(msg.is_bigendian),
        max_points=max_points,
    )


def transform_sensor_points_to_base(
    points_xyz: Iterable[tuple[float, float, float]],
    *,
    xyz_m: tuple[float, float, float],
    rpy_rad: tuple[float, float, float],
) -> list[tuple[float, float, float]]:
    """Transform 3D sensor-frame points into robot base_foot (x forward, y left, z up)."""
    roll, pitch, yaw = rpy_rad
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    r00 = cy * cp
    r01 = cy * sp * sr - sy * cr
    r02 = cy * sp * cr + sy * sr
    r10 = sy * cp
    r11 = sy * sp * sr + cy * cr
    r12 = sy * sp * cr - cy * sr
    r20 = -sp
    r21 = cp * sr
    r22 = cp * cr
    tx, ty, tz = xyz_m
    out: list[tuple[float, float, float]] = []
    for px, py, pz in points_xyz:
        bx = r00 * px + r01 * py + r02 * pz + tx
        by = r10 * px + r11 * py + r12 * pz + ty
        bz = r20 * px + r21 * py + r22 * pz + tz
        out.append((bx, by, bz))
    return out


def fuse_asymmetric_lidars_to_scan(
    front_points_sensor: Iterable[tuple[float, float, float]],
    rear_points_sensor: Iterable[tuple[float, float, float]],
    *,
    scan_origin_x_m: float = 0.08,
    num_bins: int = 360,
    range_min: float = 0.12,
    range_max: float = 16.0,
    min_obstacle_z_m: float = 0.08,
    max_obstacle_z_m: float = 0.55,
    rear_extrinsic_margin_m: float = 0.05,
) -> list[float]:
    """Project front (+40 deg tilted) & rear (180 deg obstacle-only) 3D points into a 360-deg LaserScan.

    Rear MID-360 points are strictly isolated to local obstacle ranges (pulled closer by
    rear_extrinsic_margin_m to absorb uncalibrated mount uncertainty) and never enter SLAM.
    """
    ranges = [range_max] * num_bins
    angle_min = -math.pi
    step = (2.0 * math.pi) / num_bins

    front_base = transform_sensor_points_to_base(
        front_points_sensor,
        xyz_m=FRONT_MID360_EXTRINSIC["xyz_m"],
        rpy_rad=FRONT_MID360_EXTRINSIC["rpy_rad"],
    )
    rear_base = transform_sensor_points_to_base(
        rear_points_sensor,
        xyz_m=REAR_MID360_EXTRINSIC["xyz_m"],
        rpy_rad=REAR_MID360_EXTRINSIC["rpy_rad"],
    )

    for is_rear, cloud in ((False, front_base), (True, rear_base)):
        margin = rear_extrinsic_margin_m if is_rear else 0.0
        for bx, by, bz in cloud:
            if not (min_obstacle_z_m <= bz <= max_obstacle_z_m):
                continue
            if -0.26 <= bx <= 0.26 and -0.20 <= by <= 0.20:
                continue
            lx = bx - scan_origin_x_m
            ly = by
            dist = max(range_min, math.hypot(lx, ly) - margin)
            if dist >= range_max:
                continue
            ang = math.atan2(ly, lx)
            idx = int((ang - angle_min) / step) % num_bins
            if dist < ranges[idx]:
                ranges[idx] = round(dist, 4)
    return ranges


def build_localization_status_payload(
    aligner: SingleAntennaRtkAligner,
    *,
    stamp_ns: int,
    front_fresh: bool,
    d435_fresh: bool,
    rear_fresh: bool,
    odom_pose: Optional[dict] = None,
    slam_backend: str = "auto",
) -> dict:
    fix = aligner.last_fix
    map_pose = aligner.t_map_odom.apply_pose(odom_pose) if isinstance(odom_pose, dict) else None
    drift_m = round(math.hypot(aligner.t_map_odom.tx, aligner.t_map_odom.ty), 3)
    return {
        "schema_version": 1,
        "stamp_ns": int(stamp_ns),
        "global_frame": "map",
        "tracking_frame": "odom",
        "robot_base_frame": "base_foot",
        "slam_backend": str(slam_backend or "auto"),
        "mode": aligner.mode,
        "aligned": bool(aligner.aligned),
        "t_map_odom": aligner.t_map_odom.to_list(),
        "drift_correction_m": drift_m,
        "drift_yaw_deg": round(math.degrees(aligner.t_map_odom.yaw), 2),
        "procrustes_rms_m": aligner.last_rms_m,
        "updates_applied": aligner.updates_applied,
        "map_pose": (
            {"x": round(map_pose["x"], 4), "y": round(map_pose["y"], 4), "yaw": round(map_pose.get("yaw", 0.0), 5)}
            if map_pose
            else None
        ),
        "rtk": {
            "fix_quality": fix.fix_quality if fix else 0,
            "quality_label": fix.quality_label if fix else "WAITING",
            "admitted_tight": bool(fix.admitted_tight) if fix else False,
            "satellites": fix.satellites if fix else 0,
            "hdop": fix.hdop if fix else 99.9,
            "lla": [round(fix.latitude, 7), round(fix.longitude, 7), round(fix.altitude, 3)] if fix and fix.fix_quality > 0 else None,
            "enu_xy": aligner.last_enu,
        },
        "sensors": {
            "front_mid360": {
                "ip": FRONT_MID360_EXTRINSIC["ip"],
                "frame": "front_mid360",
                "pitch_deg": 40.0,
                "role": "slam_and_forward_obstacle",
                "slam_eligible": True,
                "fresh": bool(front_fresh),
            },
            "d435_rgbd": {
                "frame": "camera_color_optical_frame",
                "role": "visual_and_semantic_depth",
                "slam_eligible": True,
                "fresh": bool(d435_fresh),
            },
            "rear_mid360": {
                "ip": REAR_MID360_EXTRINSIC["ip"],
                "frame": "rear_mid360",
                "yaw_deg": 180.0,
                "role": "local_obstacle_only",
                "slam_eligible": False,
                "extrinsic_margin_m": REAR_MID360_EXTRINSIC["extrinsic_margin_m"],
                "fresh": bool(rear_fresh),
            },
        },
    }


def _run_ros_bridge(args) -> None:
    import rclpy
    from nav_msgs.msg import Odometry
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from rosgraph_msgs.msg import Clock
    from sensor_msgs.msg import LaserScan, PointCloud2
    from std_msgs.msg import String

    origin_lla = tuple(float(v) for v in args.origin_lla)
    init_tf = SE2Transform.from_list(args.initial_t_map_odom) if args.initial_t_map_odom else None
    aligner = SingleAntennaRtkAligner(
        origin_lla,
        lever_arm_xy=(args.rtk_lever_x, args.rtk_lever_y),
        min_span_m=args.min_align_span_m,
        initial_transform=init_tf,
    )

    class SlamGnssBridgeNode(Node):
        def __init__(self):
            super().__init__("edge_slam_gnss_bridge")
            self.clock_ns: Optional[int] = None
            self.last_odom: Optional[dict] = None
            self.last_odom_mono = 0.0
            self.last_rtk_mono = 0.0
            self.last_scan_mono = 0.0
            self.front_cloud_pts: list[tuple[float, float, float]] = []
            self.front_cloud_mono = 0.0
            self.rear_cloud_pts: list[tuple[float, float, float]] = []
            self.rear_cloud_mono = 0.0
            self.sim_cum_dist = 0.0
            self.sim_prev_truth: Optional[tuple[float, float]] = None

            self.status_pub = self.create_publisher(String, "/edge/localization/status", 10)
            self.pose_repub = (
                self.create_publisher(Odometry, args.republish_pose_topic, 10)
                if args.republish_pose_topic
                else None
            )
            self.scan_pub = (
                self.create_publisher(LaserScan, args.scan_out_topic, qos_profile_sensor_data)
                if args.fuse_mid360_scan
                else None
            )
            self.rtk_sim_pub = self.create_publisher(String, args.rtk_topic, 10) if args.sim_campus_fixture else None
            self.drifted_odom_pub = (
                self.create_publisher(Odometry, args.drifted_odom_out, 10)
                if args.sim_campus_fixture and args.drifted_odom_out
                else None
            )

            self.create_subscription(Clock, "/clock", self.on_clock, qos_profile_sensor_data)
            self.create_subscription(Odometry, args.odom_topic, self.on_odom, qos_profile_sensor_data)
            self.create_subscription(LaserScan, args.scan_out_topic, self.on_scan, qos_profile_sensor_data)
            self.create_subscription(String, args.rtk_topic, self.on_rtk, 10)
            self.front_cloud_sub = None
            self.rear_cloud_sub = None
            if args.fuse_mid360_scan:
                self.create_timer(0.50, self.discover_cloud_topics)
                self.create_timer(0.10, self.publish_fused_scan)
            if args.passthrough_scan_topic and args.passthrough_scan_topic != args.scan_out_topic:
                if self.scan_pub is None:
                    self.scan_pub = self.create_publisher(LaserScan, args.scan_out_topic, qos_profile_sensor_data)
                self.create_subscription(LaserScan, args.passthrough_scan_topic, self.on_passthrough_scan, qos_profile_sensor_data)
            if args.sim_campus_fixture:
                self.create_subscription(Odometry, args.sim_truth_topic, self.on_sim_truth, qos_profile_sensor_data)
            self.create_timer(0.2, self.publish_status)

        def discover_cloud_topics(self) -> None:
            if self.front_cloud_sub is not None and self.rear_cloud_sub is not None:
                return
            topic_types = dict(self.get_topic_names_and_types())
            for attr, topic, cb in (
                ("front_cloud_sub", args.front_cloud_topic, self.on_front_cloud),
                ("rear_cloud_sub", args.rear_cloud_topic, self.on_rear_cloud),
            ):
                if getattr(self, attr) is not None or not topic:
                    continue
                types = topic_types.get(topic, [])
                if not types:
                    continue
                t_name = types[0]
                if t_name == "sensor_msgs/msg/PointCloud2":
                    setattr(self, attr, self.create_subscription(PointCloud2, topic, cb, qos_profile_sensor_data))
                elif t_name == "livox_ros_driver2/msg/CustomMsg":
                    try:
                        from rosidl_runtime_py.utilities import get_message
                        setattr(self, attr, self.create_subscription(get_message(t_name), topic, cb, qos_profile_sensor_data))
                    except (ImportError, AttributeError, ValueError):
                        pass

        def now_ns(self) -> int:
            return self.clock_ns if self.clock_ns is not None else time.time_ns()

        def on_clock(self, msg: Clock) -> None:
            self.clock_ns = msg.clock.sec * 1_000_000_000 + msg.clock.nanosec

        def on_scan(self, _msg: LaserScan) -> None:
            self.last_scan_mono = time.monotonic()

        def on_passthrough_scan(self, msg: LaserScan) -> None:
            if self.scan_pub is None or not msg.ranges:
                return
            mono = time.monotonic()
            # Prefer dual MID-360 fused scan if clouds are actively arriving; otherwise bridge native /obstacle_scan
            if (mono - self.front_cloud_mono) <= 0.6 or (mono - self.rear_cloud_mono) <= 0.6:
                return
            out = LaserScan()
            out.header.stamp = msg.header.stamp
            if out.header.stamp.sec == 0 and out.header.stamp.nanosec == 0:
                now_ns = self.now_ns()
                out.header.stamp.sec = int(now_ns // 1_000_000_000)
                out.header.stamp.nanosec = int(now_ns % 1_000_000_000)
            out.header.frame_id = args.scan_frame_id
            out.angle_min = msg.angle_min
            out.angle_max = msg.angle_max
            out.angle_increment = msg.angle_increment
            out.time_increment = msg.time_increment
            out.scan_time = msg.scan_time
            out.range_min = msg.range_min
            out.range_max = msg.range_max
            out.ranges = list(msg.ranges)
            out.intensities = list(msg.intensities)
            self.scan_pub.publish(out)
            self.last_scan_mono = mono

        def on_front_cloud(self, msg) -> None:
            self.front_cloud_pts = extract_cloud_message_xyz(msg)
            self.front_cloud_mono = time.monotonic()

        def on_rear_cloud(self, msg) -> None:
            self.rear_cloud_pts = extract_cloud_message_xyz(msg)
            self.rear_cloud_mono = time.monotonic()

        def publish_fused_scan(self) -> None:
            if self.scan_pub is None:
                return
            mono = time.monotonic()
            f_pts = self.front_cloud_pts if (mono - self.front_cloud_mono) <= 0.6 else []
            r_pts = self.rear_cloud_pts if (mono - self.rear_cloud_mono) <= 0.6 else []
            if not f_pts and not r_pts:
                return
            num_bins = 360
            ranges = fuse_asymmetric_lidars_to_scan(f_pts, r_pts, num_bins=num_bins)
            now_ns = self.now_ns()
            scan = LaserScan()
            scan.header.stamp.sec = int(now_ns // 1_000_000_000)
            scan.header.stamp.nanosec = int(now_ns % 1_000_000_000)
            scan.header.frame_id = args.scan_frame_id
            scan.angle_min = -math.pi
            scan.angle_max = math.pi - (2.0 * math.pi / num_bins)
            scan.angle_increment = (2.0 * math.pi) / num_bins
            scan.range_min = 0.12
            scan.range_max = 16.0
            scan.ranges = [float(v) for v in ranges]
            self.scan_pub.publish(scan)
            self.last_scan_mono = mono

        def on_odom(self, msg: Odometry) -> None:
            p = msg.pose.pose.position
            q = msg.pose.pose.orientation
            yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
            if all(math.isfinite(v) for v in (p.x, p.y, yaw)):
                self.last_odom = {"x": p.x, "y": p.y, "yaw": yaw}
                self.last_odom_mono = time.monotonic()
                if self.pose_repub is not None:
                    out = Odometry()
                    out.header.stamp = msg.header.stamp
                    if out.header.stamp.sec == 0 and out.header.stamp.nanosec == 0:
                        now_ns = self.now_ns()
                        out.header.stamp.sec = int(now_ns // 1_000_000_000)
                        out.header.stamp.nanosec = int(now_ns % 1_000_000_000)
                    out.header.frame_id = "odom"
                    out.child_frame_id = "base_foot"
                    out.pose = msg.pose
                    out.twist = msg.twist
                    self.pose_repub.publish(out)

        def on_rtk(self, msg: String) -> None:
            if self.last_odom is None:
                return
            try:
                obs = parse_rtk_gngga_json(msg.data)
            except ValueError:
                return
            self.last_rtk_mono = time.monotonic()
            aligner.observe_rtk(
                obs,
                odom_x=self.last_odom["x"],
                odom_y=self.last_odom["y"],
                odom_yaw=self.last_odom["yaw"],
            )

        def on_sim_truth(self, msg: Odometry) -> None:
            """In Gazebo fixture mode: emit realistic indoor/outdoor /rtk/gngga & optional drifted SLAM odom."""
            tx = msg.pose.pose.position.x
            ty = msg.pose.pose.position.y
            tz = msg.pose.pose.position.z
            q = msg.pose.pose.orientation
            tyaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
            if self.sim_prev_truth is not None:
                self.sim_cum_dist += math.hypot(tx - self.sim_prev_truth[0], ty - self.sim_prev_truth[1])
            self.sim_prev_truth = (tx, ty)

            if self.drifted_odom_pub is not None:
                inv_drift = SE2Transform(
                    args.sim_drift_x_per_m * self.sim_cum_dist,
                    args.sim_drift_y_per_m * self.sim_cum_dist,
                    args.sim_drift_yaw_rad,
                )
                ox, oy = inv_drift.apply_point([tx, ty])
                oyaw = wrap_angle(tyaw + args.sim_drift_yaw_rad)
                out = Odometry()
                out.header.stamp = msg.header.stamp
                out.header.frame_id = "odom"
                out.child_frame_id = "base_link"
                out.pose.pose.position.x = ox
                out.pose.pose.position.y = oy
                out.pose.pose.position.z = tz
                out.pose.pose.orientation.z = math.sin(0.5 * oyaw)
                out.pose.pose.orientation.w = math.cos(0.5 * oyaw)
                out.twist = msg.twist
                self.drifted_odom_pub.publish(out)

            in_foyer = -6.0 <= tx < 5.5 and -6.0 <= ty <= 6.0
            in_eaves = 5.5 <= tx < 8.2 and -4.0 <= ty <= 4.0
            if in_foyer:
                qual, sats, hdop = 0, 0, 99.9
            elif in_eaves:
                qual, sats, hdop = 5, 11, 1.9
            else:
                qual, sats, hdop = 4, 24, 0.68

            lx, ly = args.rtk_lever_x, args.rtk_lever_y
            ant_e = tx + math.cos(tyaw) * lx - math.sin(tyaw) * ly
            ant_n = ty + math.sin(tyaw) * lx + math.cos(tyaw) * ly
            lat, lon, alt = enu_to_lla(ant_e, ant_n, tz + 0.32, origin_lla)
            gga = format_gngga(lat, lon, alt, fix_quality=qual, satellites=sats, hdop=hdop)
            payload = {"gngga": gga, "lla": [round(lat, 8), round(lon, 8), round(alt, 3)] if qual > 0 else [0.0, 0.0, 0.0]}
            if self.rtk_sim_pub is not None:
                s_msg = String()
                s_msg.data = json.dumps(payload, separators=(",", ":"))
                self.rtk_sim_pub.publish(s_msg)

        def publish_status(self) -> None:
            mono = time.monotonic()
            if self.last_rtk_mono > 0 and (mono - self.last_rtk_mono) > 2.5:
                aligner.mark_rtk_timeout()
            odom_fresh = self.last_odom is not None and (mono - self.last_odom_mono) <= 1.5
            scan_fresh = self.last_scan_mono > 0 and (mono - self.last_scan_mono) <= 1.5
            data = build_localization_status_payload(
                aligner,
                stamp_ns=self.now_ns(),
                front_fresh=odom_fresh or (mono - self.front_cloud_mono <= 1.5),
                d435_fresh=odom_fresh,
                rear_fresh=scan_fresh or (mono - self.rear_cloud_mono <= 1.5),
                odom_pose=self.last_odom,
                slam_backend=args.slam_backend,
            )
            msg = String()
            msg.data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            self.status_pub.publish(msg)

    rclpy.init()
    node = SlamGnssBridgeNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--origin-lla", nargs=3, type=float, default=[52.002120, 4.371850, 2.40],
                   metavar=("LAT", "LON", "ALT"))
    p.add_argument("--odom-topic", default="/edge/perception/pose")
    p.add_argument("--republish-pose-topic", default="")
    p.add_argument("--rtk-topic", default="/rtk/gngga")
    p.add_argument("--slam-backend", default="auto")
    p.add_argument("--fuse-mid360-scan", action="store_true")
    p.add_argument("--front-cloud-topic", default="/livox/lidar_192_168_123_210")
    p.add_argument("--rear-cloud-topic", default="/livox/lidar_192_168_123_211")
    p.add_argument("--passthrough-scan-topic", default="")
    p.add_argument("--scan-out-topic", default="/scan")
    p.add_argument("--scan-frame-id", default="laser_link")
    p.add_argument("--rtk-lever-x", type=float, default=-0.08)
    p.add_argument("--rtk-lever-y", type=float, default=0.0)
    p.add_argument("--min-align-span-m", type=float, default=1.20)
    p.add_argument("--initial-t-map-odom", nargs=3, type=float, default=None)
    p.add_argument("--sim-campus-fixture", action="store_true")
    p.add_argument("--sim-truth-topic", default="/odom")
    p.add_argument("--drifted-odom-out", default="")
    p.add_argument("--sim-drift-x-per-m", type=float, default=0.0)
    p.add_argument("--sim-drift-y-per-m", type=float, default=0.0)
    p.add_argument("--sim-drift-yaw-rad", type=float, default=0.0)
    args = p.parse_args()
    _run_ros_bridge(args)


if __name__ == "__main__":
    main()
