"""SLAM-agnostic Odometry + single-antenna /rtk/gngga dual-frame bridge & dual-MID360 /scan fusion.

Note (SDD-077 / SDD-094): On Jetson Orin NX and Linux real-time deployments, the C++20
``edge_perception_cpp/slam_gnss_bridge_node`` (compiled into ``edge_realtime_node``) is the
primary high-frequency data-plane runtime. This module provides the pure-Python reference
implementation and compatibility fallback (selectable via ``EDGE_SLAM_BRIDGE_BACKEND=python``).
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import struct
import time
from typing import Iterable, Optional

from edge_contracts.calibration_registry import (
    DEFAULT_ACTIVE_CALIBRATION_PATH,
    evaluate_calibration_lifecycle,
    load_active_calibration,
)
from edge_contracts.gnss_enu import (
    SE2Transform,
    SingleAntennaRtkAligner,
    enu_to_lla,
    format_gngga,
    parse_navsatfix_observation,
    parse_rtk_gngga_json,
    wrap_angle,
)
from edge_contracts.gnss_relocalization import (
    EpochContinuousOdomFuser,
    GnssSlamFusionEngine,
    StructuralScanMatcher,
    load_warm_pose_cache,
    save_warm_pose_cache,
    scan_ranges_to_base_points,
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
D435_NOMINAL_EXTRINSIC = {
    "frame": "camera_color_optical_frame",
    "xyz_m": (0.225, 0.000, 0.165),
    "hfov_rad": math.radians(86.0),
    "vfov_rad": math.radians(57.0),
    "extrinsic_margin_m": 0.04,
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
    front_observed: Optional[bool] = None,
    rear_observed: Optional[bool] = None,
    self_box_xy_m: tuple[float, float] = (0.26, 0.20),
) -> list[float]:
    """Project front (+40 deg tilted) & rear (180 deg obstacle-only) 3D points into a 360-deg LaserScan.

    Rear MID-360 points are strictly isolated to local obstacle ranges (pulled closer by
    rear_extrinsic_margin_m to absorb uncalibrated mount uncertainty) and never enter SLAM.
    Hemispheres without an active, fresh sensor emit ``math.nan`` (unobserved) rather than
    fabricating ``range_max`` (16 m) free space.
    """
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

    has_front = bool(front_base) if front_observed is None else bool(front_observed and front_base)
    has_rear = bool(rear_base) if rear_observed is None else bool(rear_observed and rear_base)

    ranges: list[float] = []
    for idx in range(num_bins):
        ang = angle_min + (idx + 0.5) * step
        in_front_hemi = math.cos(ang) >= 0.0
        observed = has_front if in_front_hemi else has_rear
        ranges.append(float(range_max) if observed else math.nan)

    for is_rear, cloud in ((False, front_base), (True, rear_base)):
        margin = rear_extrinsic_margin_m if is_rear else 0.0
        for bx, by, bz in cloud:
            if not (min_obstacle_z_m <= bz <= max_obstacle_z_m):
                continue
            if -self_box_xy_m[0] <= bx <= self_box_xy_m[0] and -self_box_xy_m[1] <= by <= self_box_xy_m[1]:
                continue
            lx = bx - scan_origin_x_m
            ly = by
            dist = max(range_min, math.hypot(lx, ly) - margin)
            if dist >= range_max:
                continue
            ang = math.atan2(ly, lx)
            idx = int((ang - angle_min) / step) % num_bins
            cur = ranges[idx]
            if math.isnan(cur) or dist < cur:
                ranges[idx] = round(dist, 4)
    return ranges


def project_depth_image_to_scan(
    data: bytes | memoryview,
    *,
    width: int,
    height: int,
    step: int,
    encoding: str,
    hfov_rad: float = D435_NOMINAL_EXTRINSIC["hfov_rad"],
    camera_xyz_m: tuple[float, float, float] = D435_NOMINAL_EXTRINSIC["xyz_m"],
    scan_origin_x_m: float = 0.08,
    num_bins: int = 360,
    range_min: float = 0.12,
    range_max: float = 16.0,
    min_depth_m: float = 0.15,
    max_depth_m: float = 5.50,
    extrinsic_margin_m: float = D435_NOMINAL_EXTRINSIC["extrinsic_margin_m"],
) -> tuple[list[float], dict[str, Optional[float]]]:
    """Project an uncalibrated/nominal RGB-D depth frame (16UC1 mm or 32FC1 m) into LaserScan bins.

    Samples the central obstacle band [0.30*H, 0.56*H] to reject ceiling glare and flat ground,
    returning (ranges, {"left": m, "center": m, "right": m}). Bins outside the camera HFOV or
    without valid depth pixels remain ``math.nan`` (unobserved by RGB-D) rather than ``range_max``.
    """
    ranges = [math.nan] * num_bins
    sectors: dict[str, list[float]] = {"left": [], "center": [], "right": []}
    if width <= 0 or height <= 0 or step <= 0 or len(data) < height * step:
        return ranges, {"left": None, "center": None, "right": None}

    enc = str(encoding).lower()
    if enc not in ("16uc1", "mono16", "32fc1"):
        return ranges, {"left": None, "center": None, "right": None}

    buf = memoryview(data)
    y0, y1 = max(0, int(height * 0.30)), min(height, int(height * 0.56))
    step_y = max(1, (y1 - y0) // 16)
    step_x = max(1, width // 72)
    fx = (0.5 * width) / math.tan(0.5 * hfov_rad)
    cx = 0.5 * (width - 1)
    cam_x, cam_y, _ = camera_xyz_m
    angle_min = -math.pi
    ang_step = (2.0 * math.pi) / num_bins

    for x in range(0, width, step_x):
        col_depths: list[float] = []
        for y in range(y0, y1, step_y):
            if enc in ("16uc1", "mono16"):
                off = y * step + x * 2
                if off + 2 <= len(buf):
                    mm = struct.unpack_from("<H", buf, off)[0]
                    if mm > 0:
                        d_m = mm * 0.001
                        if min_depth_m <= d_m <= max_depth_m:
                            col_depths.append(d_m)
            else:
                off = y * step + x * 4
                if off + 4 <= len(buf):
                    d_m = struct.unpack_from("<f", buf, off)[0]
                    if math.isfinite(d_m) and min_depth_m <= d_m <= max_depth_m:
                        col_depths.append(float(d_m))
        if not col_depths:
            continue
        col_depths.sort()
        # Use 10th percentile per column to suppress single-pixel flying-pixel noise
        z_cam = col_depths[max(0, int(len(col_depths) * 0.10))]
        if x < width / 3:
            sectors["left"].append(z_cam)
        elif x < (2 * width) / 3:
            sectors["center"].append(z_cam)
        else:
            sectors["right"].append(z_cam)

        # Optical frame: +Z forward, +X right -> base_foot: +X forward, +Y left
        x_cam = ((x - cx) / fx) * z_cam
        bx = cam_x + z_cam
        by = cam_y - x_cam
        lx = bx - scan_origin_x_m
        ly = by
        dist = max(range_min, math.hypot(lx, ly) - extrinsic_margin_m)
        ang = math.atan2(ly, lx)
        idx = int((ang - angle_min) / ang_step) % num_bins
        clamped = round(min(float(range_max), dist), 4)
        cur = ranges[idx]
        if math.isnan(cur) or clamped < cur:
            ranges[idx] = clamped

    sector_summary: dict[str, Optional[float]] = {}
    for k, vals in sectors.items():
        if vals:
            vals.sort()
            sector_summary[k] = round(vals[max(0, int(len(vals) * 0.10))], 3)
        else:
            sector_summary[k] = None
    return ranges, sector_summary


def merge_scan_ranges(*layers: Iterable[float], range_max: float = 16.0) -> list[float]:
    """Monotonically fuse multiple LaserScan range arrays while preserving unobserved NaN bins."""
    materialized = [list(layer) for layer in layers if layer]
    if not materialized:
        return []
    n = len(materialized[0])
    out = [math.nan] * n
    for layer in materialized:
        if len(layer) != n:
            continue
        for i, val in enumerate(layer):
            if math.isnan(val):
                continue
            bounded = float(range_max) if val == math.inf else float(min(range_max, val))
            if math.isnan(out[i]) or bounded < out[i]:
                out[i] = bounded
    return out


def build_localization_status_payload(
    aligner: SingleAntennaRtkAligner | GnssSlamFusionEngine,
    *,
    stamp_ns: int,
    front_fresh: bool,
    d435_fresh: bool,
    rear_fresh: bool,
    odom_pose: Optional[dict] = None,
    slam_backend: str = "auto",
    calibration_state: str = "uncalibrated_nominal",
    calibration_revision: Optional[str] = None,
    fast_livo2_active: bool = False,
    fast_livo2_cloud_fresh: bool = False,
    active_scan_sources: tuple[str, ...] = (),
    d435_sectors_m: Optional[dict[str, Optional[float]]] = None,
    perception_engine: str = "python",
    slam_degraded: bool = False,
    degeneration_events: int = 0,
) -> dict:
    fix = aligner.last_fix
    map_pose = aligner.t_map_odom.apply_pose(odom_pose) if aligner.aligned and isinstance(odom_pose, dict) else None
    drift_m = round(math.hypot(aligner.t_map_odom.tx, aligner.t_map_odom.ty), 3)
    pos_std = getattr(aligner, "pos_std_m", 0.03 if aligner.aligned else 99.9)
    yaw_std = getattr(aligner, "yaw_std_deg", 0.8 if aligner.aligned else 180.0)
    lever_xy = getattr(aligner, "lever_arm_xy", (-0.08, 0.0))
    return {
        "schema_version": 1,
        "stamp_ns": int(stamp_ns),
        "global_frame": "map",
        "tracking_frame": "odom",
        "robot_base_frame": "base_foot",
        "slam_backend": str(slam_backend or "auto"),
        "perception_engine": str(perception_engine or "python"),
        "fast_livo2_active": bool(fast_livo2_active),
        "fast_livo2_cloud_fresh": bool(fast_livo2_cloud_fresh),
        "slam_degraded": bool(slam_degraded or getattr(aligner, "slam_degraded", False)),
        "degeneration_events": int(degeneration_events),
        "calibration_state": str(calibration_state or "uncalibrated_nominal"),
        "calibration_revision": calibration_revision,
        "active_scan_sources": list(active_scan_sources),
        "d435_sectors_m": d435_sectors_m or {"left": None, "center": None, "right": None},
        "mode": aligner.mode,
        "aligned": bool(aligner.aligned),
        "reloc_method": str(getattr(aligner, "reloc_method", "prior_transform" if aligner.aligned else "pending")),
        "observability": str(getattr(aligner, "observability", "unknown")),
        "bootstrap_recommended": bool(getattr(aligner, "bootstrap_recommended", False)),
        "pos_std_m": round(float(pos_std), 4),
        "yaw_std_deg": round(float(yaw_std), 3),
        "outliers_rejected": int(getattr(aligner, "outliers_rejected", 0)),
        "indoor_refinements": int(getattr(aligner, "indoor_refinements", 0)),
        "lever_arm_xy": [round(float(v),4) for v in lever_xy] if lever_xy is not None else None,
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
            "admitted_coarse": bool(getattr(fix, "admitted_coarse", fix.admitted_tight)) if fix else False,
            "pos_std_m": round(fix.pos_std_m,4) if fix and fix.pos_std_m is not None else None,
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


def _resolve_prior_map_dir(prior_map_path: str) -> Optional[Path]:
    if not prior_map_path:
        return None
    p = Path(prior_map_path)
    if p.is_file():
        return p.parent
    if not p.is_dir():
        return None
    if (p / "occupancy.json").is_file() or (p / "indoor_reloc_grid.json").is_file():
        return p
    # MapStore layout: <state_dir>/<map_id>/<64-hex-revision>/
    rev_dirs = [
        sub for sub in p.iterdir()
        if sub.is_dir() and ((sub / "occupancy.json").is_file() or (sub / "indoor_reloc_grid.json").is_file())
    ]
    if not rev_dirs:
        return None
    rev_dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    return rev_dirs[0]


def _load_optional_structural_matcher(prior_map_path: str) -> tuple[Optional[StructuralScanMatcher], Optional[list[float]]]:
    rev_dir = _resolve_prior_map_dir(prior_map_path)
    if rev_dir is None:
        return None, None
    reloc_file = rev_dir / "indoor_reloc_grid.json"
    occ = reloc_file if reloc_file.is_file() else (rev_dir / "occupancy.json")
    man = rev_dir / "manifest.json"
    if not occ.is_file():
        return None, None
    try:
        grid = json.loads(occ.read_bytes().decode("utf-8"))
        anchors: list[list[float]] = []
        map_enu_origin: Optional[list[float]] = None
        if man.is_file():
            mdata = json.loads(man.read_bytes().decode("utf-8")).get("metadata") or {}
            if isinstance(mdata.get("enu_origin"), list) and len(mdata["enu_origin"]) == 3:
                map_enu_origin = [float(v) for v in mdata["enu_origin"]]
            anchors.extend(mdata.get("indoor_reloc_anchors") or [])
            for sem in (mdata.get("semantic") or []):
                if isinstance(sem, dict) and sem.get("environment") == "indoor" and isinstance(sem.get("entrance_pose"), list):
                    pt = [float(sem["entrance_pose"][0]), float(sem["entrance_pose"][1])]
                    if all(math.dist(pt, a) >= 0.5 for a in anchors):
                        anchors.append(pt)
        return StructuralScanMatcher(grid, indoor_anchors=anchors or None), map_enu_origin
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def _create_ros_bridge_node(args):
    from nav_msgs.msg import Odometry
    from rclpy.node import Node
    from rclpy.qos import QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
    from rosgraph_msgs.msg import Clock
    from sensor_msgs.msg import Image, LaserScan, NavSatFix, PointCloud2
    from std_msgs.msg import String

    tracking = None
    if args.tracking_manifest:
        from perception.tracking_gnss import VehicleTracking
        tracking = VehicleTracking(args.tracking_manifest)
        if (args.republish_pose_topic or args.sim_campus_fixture or args.initial_t_map_odom or args.origin_lla_explicit
                or args.prior_map_path or args.warm_pose_cache or args.fallback_odom_topic or args.fuse_mid360_scan):
            raise ValueError("vehicle_tracking_requires_independent_epoch_and_external_obstacles")
    matcher, map_origin_lla = _load_optional_structural_matcher(args.prior_map_path)
    origin_lla = (
        None if tracking else
        tuple(float(v) for v in map_origin_lla)
        if (map_origin_lla is not None and not getattr(args, "origin_lla_explicit", False))
        else tuple(float(v) for v in args.origin_lla)
    )
    init_tf = SE2Transform.from_list(args.initial_t_map_odom) if args.initial_t_map_odom else None
    warm_pose = load_warm_pose_cache(args.warm_pose_cache) if args.warm_pose_cache else None
    aligner = GnssSlamFusionEngine(
        origin_lla,
        lever_arm_xy=None if tracking else (args.rtk_lever_x, args.rtk_lever_y),
        min_span_m=args.min_align_span_m,
        initial_transform=init_tf,
        structural_matcher=matcher,
        warm_pose=warm_pose,
    )
    odom_fuser = EpochContinuousOdomFuser()
    reliable_scan_qos = QoSProfile(depth=5, reliability=ReliabilityPolicy.RELIABLE)

    class SlamGnssBridgeNode(Node):
        def __init__(self):
            super().__init__("edge_slam_gnss_bridge")
            self.clock_ns: Optional[int] = None
            self.last_odom: Optional[dict] = None
            self.last_odom_mono = 0.0
            self.last_odom_stamp_ns = self.livo_stamp_ns = 0
            self.republished_stamp_ns=0
            self.livo_odom: Optional[dict] = None
            self.livo_odom_mono = 0.0
            self.livo_cloud_mono = 0.0
            self.livo_odom_sub = None
            self.livo_cloud_sub = None
            self.active_cal_path = os.environ.get("EDGE_ACTIVE_CALIBRATION_PATH", DEFAULT_ACTIVE_CALIBRATION_PATH)
            self.active_cal_record: Optional[dict] = None
            self.active_cal_stat: Optional[tuple[int, int]] = None
            self.active_cal_check_mono = 0.0
            self.last_rtk_mono = 0.0
            self.last_scan_mono = 0.0
            self.last_scan_pts: list[tuple[float, float]] = []
            self.last_scan_match_mono = 0.0
            self.last_warm_save_mono = 0.0
            self.last_speed_mps = 0.0
            self.navsat_sub = None
            self.front_cloud_pts: list[tuple[float, float, float]] = []
            self.front_cloud_mono = 0.0
            self.rear_cloud_pts: list[tuple[float, float, float]] = []
            self.rear_cloud_mono = 0.0
            self.depth_scan_ranges: list[float] = []
            self.depth_sectors_m: dict[str, Optional[float]] = {"left": None, "center": None, "right": None}
            self.depth_mono = 0.0
            self.ext_perc_status: Optional[dict] = None
            self.ext_perc_mono = 0.0
            self.sim_cum_dist = 0.0
            self.sim_prev_truth: Optional[tuple[float, float]] = None

            self.status_pub = self.create_publisher(String, "/edge/localization/status", 10)
            self.pose_repub = (
                self.create_publisher(Odometry, args.republish_pose_topic, 10)
                if args.republish_pose_topic
                else None
            )
            fuse_locally = bool(args.fuse_mid360_scan and not args.external_scan_fusion)
            self.scan_pub = (
                self.create_publisher(LaserScan, args.scan_out_topic, reliable_scan_qos)
                if fuse_locally
                else None
            )
            self.rtk_sim_pub = self.create_publisher(String, args.rtk_topic, 10) if args.sim_campus_fixture else None
            self.drifted_odom_pub = (
                self.create_publisher(Odometry, args.drifted_odom_out, 10)
                if args.sim_campus_fixture and args.drifted_odom_out
                else None
            )

            if tracking:
                self.create_subscription(Odometry,tracking.topic,self.on_vehicle_pose,qos_profile_sensor_data)
                self.create_subscription(String,tracking.status_topic,self.on_vehicle_health,10)
            else:
                self.create_subscription(Clock, "/clock", self.on_clock, qos_profile_sensor_data)
                self.create_subscription(Odometry, args.odom_topic, self.on_odom, qos_profile_sensor_data)
            self.create_subscription(LaserScan, args.scan_out_topic, self.on_scan, qos_profile_sensor_data)
            self.create_subscription(String, args.rtk_topic, self.on_rtk, qos_profile_sensor_data if tracking else 10)
            if args.navsatfix_topic:
                self.navsat_sub = self.create_subscription(
                    NavSatFix, args.navsatfix_topic, self.on_navsatfix, qos_profile_sensor_data
                )
            if args.external_scan_fusion:
                self.create_subscription(
                    String, args.perception_status_topic, self.on_external_perception_status, 10
                )
            self.front_cloud_sub = None
            self.rear_cloud_sub = None
            self.depth_sub = None
            if not tracking and args.slam_backend in ("auto", "fast_livo2") and args.livo_odom_topic:
                self.livo_odom_sub = self.create_subscription(
                    Odometry, args.livo_odom_topic, self.on_livo_odom, qos_profile_sensor_data
                )
            if fuse_locally:
                self.create_timer(2.0, self.discover_cloud_topics)
                self.create_timer(0.10, self.publish_fused_scan)
            elif not tracking and args.slam_backend in ("auto", "fast_livo2"):
                self.create_timer(2.5, self.discover_livo_topics)
            allow_passthrough = (
                bool(args.passthrough_scan_topic)
                and args.passthrough_scan_topic != args.scan_out_topic
                and (not args.external_scan_fusion or getattr(args, "passthrough_when_external", False))
            )
            if allow_passthrough:
                if self.scan_pub is None:
                    self.scan_pub = self.create_publisher(LaserScan, args.scan_out_topic, reliable_scan_qos)
                self.create_subscription(LaserScan, args.passthrough_scan_topic, self.on_passthrough_scan, qos_profile_sensor_data)
            if args.sim_campus_fixture:
                self.create_subscription(Odometry, args.sim_truth_topic, self.on_sim_truth, qos_profile_sensor_data)
            self.create_timer(0.2, self.publish_status)

        def on_external_perception_status(self, msg: String) -> None:
            try:
                payload = json.loads(msg.data)
            except ValueError:
                return
            if isinstance(payload, dict):
                self.ext_perc_status = payload
                self.ext_perc_mono = time.monotonic()

        def discover_livo_topics(self) -> None:
            need_cloud = self.livo_cloud_sub is None and bool(args.livo_cloud_topic)
            need_navsat = self.navsat_sub is None and not args.navsatfix_topic and self.last_rtk_mono <= 0.0
            if self.livo_odom_sub is not None and not need_cloud and not need_navsat:
                return
            topic_types = dict(self.get_topic_names_and_types())
            if self.livo_odom_sub is None and "nav_msgs/msg/Odometry" in topic_types.get(args.livo_odom_topic, []):
                self.livo_odom_sub = self.create_subscription(
                    Odometry, args.livo_odom_topic, self.on_livo_odom, qos_profile_sensor_data
                )
            if need_cloud and "sensor_msgs/msg/PointCloud2" in topic_types.get(args.livo_cloud_topic, []):
                self.livo_cloud_sub = self.create_subscription(
                    PointCloud2, args.livo_cloud_topic, self.on_livo_cloud, qos_profile_sensor_data
                )
            if need_navsat:
                for cand_fix in ("/gnss/fix", "/gps/fix", "/rtk/fix"):
                    if "sensor_msgs/msg/NavSatFix" in topic_types.get(cand_fix, []):
                        self.navsat_sub = self.create_subscription(
                            NavSatFix, cand_fix, self.on_navsatfix, qos_profile_sensor_data
                        )
                        break

        def discover_cloud_topics(self) -> None:
            all_clouds_bound = (
                (self.front_cloud_sub is not None or not args.front_cloud_topic)
                and (self.rear_cloud_sub is not None or not args.rear_cloud_topic)
                and (self.depth_sub is not None or not args.fuse_depth_fallback)
                and (self.livo_cloud_sub is not None or args.slam_backend not in ("auto", "fast_livo2") or not args.livo_cloud_topic)
            )
            if all_clouds_bound:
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

            if self.depth_sub is None and args.fuse_depth_fallback:
                depth_candidates = [
                    args.depth_topic,
                    "/camera/camera/aligned_depth_to_color/image_raw",
                    "/camera/camera/depth/image_rect_raw",
                    "/model/edge_rover/rgbd/depth/image_raw",
                ]
                for dt in depth_candidates:
                    if dt and "sensor_msgs/msg/Image" in topic_types.get(dt, []):
                        self.depth_sub = self.create_subscription(Image, dt, self.on_depth_image, qos_profile_sensor_data)
                        break

            if args.slam_backend in ("auto", "fast_livo2"):
                if self.livo_odom_sub is None and "nav_msgs/msg/Odometry" in topic_types.get(args.livo_odom_topic, []):
                    self.livo_odom_sub = self.create_subscription(
                        Odometry, args.livo_odom_topic, self.on_livo_odom, qos_profile_sensor_data
                    )
                if self.livo_cloud_sub is None and "sensor_msgs/msg/PointCloud2" in topic_types.get(args.livo_cloud_topic, []):
                    self.livo_cloud_sub = self.create_subscription(
                        PointCloud2, args.livo_cloud_topic, self.on_livo_cloud, qos_profile_sensor_data
                    )

        def now_ns(self) -> int:
            return self.clock_ns if self.clock_ns is not None else time.time_ns()

        def on_clock(self, msg: Clock) -> None:
            self.clock_ns = msg.clock.sec * 1_000_000_000 + msg.clock.nanosec

        def on_scan(self, msg: LaserScan) -> None:
            mono = time.monotonic()
            self.last_scan_mono = mono
            if tracking or not msg.ranges:
                return
            # Orin NX CPU fast-exit: skip 2D scan point projection & matching when outdoor GNSS is locked!
            if aligner.aligned and aligner.mode != "INDOOR_ODOM_HOLD":
                return
            if getattr(self, "_scan_worker_busy", False):
                return
            min_interval = 1.20 if aligner.aligned else (1.00 if aligner.observability == "degenerate_open_field" else 0.50)
            if (mono - self.last_scan_match_mono) < min_interval:
                return
            tracking_odom, _ = self._active_tracking_odom(mono)
            if tracking_odom is None:
                return
            ox, oy, oyaw = float(tracking_odom["x"]), float(tracking_odom["y"]), float(tracking_odom["yaw"])
            if aligner.aligned:
                prev_xy = getattr(self, "_last_indoor_refine_xy", None)
                if prev_xy is not None and math.hypot(ox - prev_xy[0], oy - prev_xy[1]) < 0.25:
                    return
                self._last_indoor_refine_xy = (ox, oy)
            self.last_scan_match_mono = mono
            ranges_copy = list(msg.ranges)
            ang_min = float(msg.angle_min)
            ang_inc = float(msg.angle_increment)
            r_min = max(0.20, float(msg.range_min))
            r_max = min(15.5, float(msg.range_max))
            self._scan_worker_busy = True

            def _bg_match() -> None:
                try:
                    pts = scan_ranges_to_base_points(
                        ranges_copy,
                        angle_min=ang_min,
                        angle_increment=ang_inc,
                        min_range_m=r_min,
                        max_range_m=r_max,
                    )
                    self.last_scan_pts = pts
                    aligner.try_scan_relocalization_or_refine(
                        pts,
                        odom_x=ox,
                        odom_y=oy,
                        odom_yaw=oyaw,
                    )
                finally:
                    self._scan_worker_busy = False

            import threading as _th

            _th.Thread(target=_bg_match, daemon=True).start()

        def on_passthrough_scan(self, msg: LaserScan) -> None:
            if self.scan_pub is None or not msg.ranges:
                return
            mono = time.monotonic()
            # Prefer C++ external scan fusion or local dual MID-360 fused scan if actively publishing
            if self.ext_perc_status and (mono - self.ext_perc_mono) <= 2.5 and self.ext_perc_status.get("active_scan_sources"):
                return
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

        def on_depth_image(self, msg: Image) -> None:
            scans, sectors = project_depth_image_to_scan(
                msg.data,
                width=int(msg.width),
                height=int(msg.height),
                step=int(msg.step),
                encoding=str(msg.encoding),
                num_bins=360,
            )
            self.depth_scan_ranges = scans
            self.depth_sectors_m = sectors
            self.depth_mono = time.monotonic()

        def publish_fused_scan(self) -> None:
            if self.scan_pub is None:
                return
            mono = time.monotonic()
            f_pts = self.front_cloud_pts if (mono - self.front_cloud_mono) <= 0.6 else []
            r_pts = self.rear_cloud_pts if (mono - self.rear_cloud_mono) <= 0.6 else []
            d_scan = self.depth_scan_ranges if (mono - self.depth_mono) <= 1.2 else []
            if not f_pts and not r_pts and not d_scan:
                return
            num_bins = 360
            layers: list[list[float]] = []
            if f_pts or r_pts:
                layers.append(fuse_asymmetric_lidars_to_scan(f_pts, r_pts, num_bins=num_bins))
            if d_scan:
                layers.append(d_scan)
            ranges = merge_scan_ranges(*layers, range_max=16.0)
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

        def _emit_republished_pose(self, stamp_msg, twist_msg, pose_dict: dict) -> None:
            if self.pose_repub is None:
                return
            stamp_ns=stamp_msg.sec*10**9+stamp_msg.nanosec
            if stamp_ns<=self.republished_stamp_ns:
                return
            self.republished_stamp_ns=stamp_ns
            out = Odometry()
            out.header.stamp = stamp_msg
            out.header.frame_id = "odom"
            out.child_frame_id = "base_foot"
            out.pose.pose.position.x = float(pose_dict["x"])
            out.pose.pose.position.y = float(pose_dict["y"])
            out.pose.pose.position.z = 0.0
            out.pose.pose.orientation.z = math.sin(0.5 * float(pose_dict["yaw"]))
            out.pose.pose.orientation.w = math.cos(0.5 * float(pose_dict["yaw"]))
            out.twist = twist_msg
            self.pose_repub.publish(out)

        def on_odom(self, msg: Odometry) -> None:
            stamp = msg.header.stamp.sec*10**9+msg.header.stamp.nanosec
            if stamp<=self.last_odom_stamp_ns or not -200_000_000<=self.now_ns()-stamp<=1_500_000_000:
                return
            p = msg.pose.pose.position
            q = msg.pose.pose.orientation
            yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
            if all(math.isfinite(v) for v in (p.x, p.y, yaw)):
                mono = time.monotonic()
                self.last_odom = {"x": p.x, "y": p.y, "yaw": yaw}
                self.last_odom_mono = mono
                self.last_odom_stamp_ns=stamp
                vx = float(msg.twist.twist.linear.x)
                vy = float(msg.twist.twist.linear.y)
                self.last_speed_mps = math.hypot(vx, vy) if math.isfinite(vx) and math.isfinite(vy) else 0.0
                fused = odom_fuser.ingest_wheel_imu(p.x, p.y, yaw, mono_s=stamp/1e9)
                if odom_fuser.continuity_fault:
                    return
                aligner.step_odometry(
                    (fused if self.pose_repub is not None else self.last_odom)["x"],
                    (fused if self.pose_repub is not None else self.last_odom)["y"],
                    (fused if self.pose_repub is not None else self.last_odom)["yaw"],
                    slam_degraded=odom_fuser.livo_degraded,
                )
                if self.pose_repub is not None and odom_fuser.pose_time==stamp/1e9:
                    self._emit_republished_pose(msg.header.stamp, msg.twist, fused)

        def unique_gid(self, topic, name=None):
            rows = self.get_publishers_info_by_topic(topic)
            if len(rows) != 1:
                return None
            row = rows[0]
            if name and row.node_namespace.rstrip("/")+"/"+row.node_name != name:
                return None
            gid = bytes(row.endpoint_gid)
            return gid.hex() if any(gid) else None

        def on_vehicle_pose(self, msg: Odometry) -> None:
            p, q = msg.pose.pose.position, msg.pose.pose.orientation
            yaw = math.atan2(2*(q.w*q.z+q.x*q.y),1-2*(q.y*q.y+q.z*q.z))
            if not math.isclose(sum(v*v for v in (q.x,q.y,q.z,q.w)),1.,abs_tol=.02):
                return
            mono = time.monotonic()
            now = self.now_ns()
            accepted = tracking.odometry(gid=self.unique_gid(tracking.topic,tracking.node),
                                        frame=msg.header.frame_id,child=msg.child_frame_id,
                                        stamp=msg.header.stamp.sec*10**9+msg.header.stamp.nanosec,
                                        now=now,mono=mono,x=p.x,y=p.y,yaw=yaw)
            if accepted:
                self.last_odom_mono=mono
                aligner.step_odometry(p.x,p.y,yaw)

        def on_vehicle_health(self,msg: String) -> None:
            try:
                payload=json.loads(msg.data)
            except ValueError:
                return
            if isinstance(payload,dict):
                tracking.health(payload,self.unique_gid(tracking.status_topic,tracking.node),time.monotonic())

        def on_livo_odom(self, msg: Odometry) -> None:
            stamp=msg.header.stamp.sec*10**9+msg.header.stamp.nanosec
            if stamp<=self.livo_stamp_ns or not -200_000_000<=self.now_ns()-stamp<=1_500_000_000:
                return
            p = msg.pose.pose.position
            q = msg.pose.pose.orientation
            yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
            cov = msg.pose.covariance
            pos_std = 0.02
            if len(cov) >= 8 and math.isfinite(cov[0]) and math.isfinite(cov[7]) and cov[0] > 0.0 and cov[7] > 0.0:
                pos_std = math.sqrt(0.5 * (cov[0] + cov[7]))
            mono = time.monotonic()
            if all(math.isfinite(v) for v in (p.x, p.y, yaw)):
                self.livo_odom = {"x": p.x, "y": p.y, "yaw": yaw}
                self.livo_odom_mono = mono
                self.livo_stamp_ns=stamp
                fused = odom_fuser.ingest_livo(p.x, p.y, yaw, mono_s=stamp/1e9, pos_std_m=pos_std)
                if (self.pose_repub is not None and odom_fuser.active_source=="fast_livo2" and
                        not odom_fuser.continuity_fault and odom_fuser.pose_time==stamp/1e9):
                    self._emit_republished_pose(msg.header.stamp, msg.twist, fused)

        def on_livo_cloud(self, _msg: PointCloud2) -> None:
            self.livo_cloud_mono = time.monotonic()

        def _active_tracking_odom(self, mono: float) -> tuple[Optional[dict], bool]:
            if tracking:
                pose = tracking.latest(self.now_ns(),mono)
                return pose, pose is not None
            livo_live = (
                self.livo_odom is not None
                and (mono - self.livo_odom_mono) <= 1.5
                and -200_000_000 <= self.now_ns()-self.livo_stamp_ns <= 1_500_000_000
                and not odom_fuser.livo_degraded
            )
            wheel_live = (self.last_odom is not None and mono-self.last_odom_mono<=1.5 and
                          -200_000_000<=self.now_ns()-self.last_odom_stamp_ns<=1_500_000_000)
            # Keep tracking_odom strictly in the same coordinate frame consumed by survey-session / core / gateway!
            if self.pose_repub is not None and odom_fuser.initialized:
                if (not odom_fuser.continuity_fault and (wheel_live or livo_live) and odom_fuser.pose_time is not None and
                        -.2 <= self.now_ns()/1e9-odom_fuser.pose_time <= 1.5):
                    return dict(odom_fuser.pose), livo_live
                return None,False
            if wheel_live:
                return self.last_odom, livo_live
            if livo_live:
                return self.livo_odom, True
            return None, False

        def _refresh_active_calibration(self, mono: float) -> Optional[dict]:
            if (mono - self.active_cal_check_mono) < 1.0:
                return self.active_cal_record
            self.active_cal_check_mono = mono
            if not self.active_cal_path:
                self.active_cal_record = None
                self.active_cal_stat = None
                return None
            try:
                st = os.stat(self.active_cal_path)
                sig = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                self.active_cal_record = None
                self.active_cal_stat = None
                if tracking:
                    tracking.bind_antenna(None, aligner)
                return None
            if sig != self.active_cal_stat:
                self.active_cal_record = load_active_calibration(self.active_cal_path)
                self.active_cal_stat = sig
                if tracking:
                    tracking.bind_antenna(self.active_cal_record, aligner)
                elif isinstance(self.active_cal_record, dict):
                    gnss_ext = self.active_cal_record.get("gnss_extrinsics")
                    if isinstance(gnss_ext, dict) and isinstance(gnss_ext.get("lever_arm_m"),list):
                        lev = gnss_ext["lever_arm_m"]
                        aligner.set_lever_arm(float(lev[0]), float(lev[1]))
            return self.active_cal_record

        def on_rtk(self, msg: String) -> None:
            mono = time.monotonic()
            tracking_odom, _ = self._active_tracking_odom(mono)
            if tracking_odom is None and not tracking:
                return
            try:
                obs = parse_rtk_gngga_json(msg.data)
                if tracking:
                    from perception.tracking_gnss import gga_stamp
                    now=self.now_ns()
                    owner=tracking.gnss_publishers.get(args.rtk_topic)
                    gid=self.unique_gid(args.rtk_topic,owner) if owner else None
                    tracking.received["GGA"]=dict(topic=args.rtk_topic,arrival_ns=now,quality=obs.fix_quality,
                                                  source_registered=bool(gid),source_gid=gid)
                    if gid and tracking.observation(aligner,obs,kind="GGA",gid=gid,
                                            stamp=gga_stamp(msg.data,now),now=now,mono=mono):
                        self.last_rtk_mono=mono
                    return
            except ValueError:
                return
            self.last_rtk_mono = mono
            aligner.observe_rtk(
                obs,
                odom_x=tracking_odom["x"],
                odom_y=tracking_odom["y"],
                odom_yaw=tracking_odom["yaw"],
                slam_degraded=odom_fuser.livo_degraded,
            )

        def on_navsatfix(self, msg: NavSatFix) -> None:
            mono = time.monotonic()
            # Avoid double-counting if primary /rtk/gngga stream is actively arriving
            if not tracking and self.last_rtk_mono > 0 and (mono - self.last_rtk_mono) <= 0.8:
                return
            tracking_odom, _ = self._active_tracking_odom(mono)
            if tracking_odom is None and not tracking:
                return
            try:
                obs = parse_navsatfix_observation(
                    status=int(msg.status.status),
                    latitude=float(msg.latitude),
                    longitude=float(msg.longitude),
                    altitude=float(msg.altitude),
                    position_covariance=msg.position_covariance,
                    position_covariance_type=int(msg.position_covariance_type),
                )
                if tracking:
                    owner=tracking.gnss_publishers.get(args.navsatfix_topic)
                    gid=self.unique_gid(args.navsatfix_topic,owner) if owner else None
                    tracking.received["NavSatFix"]=dict(topic=args.navsatfix_topic,arrival_ns=self.now_ns(),quality=obs.fix_quality,
                                                        source_registered=bool(gid),source_gid=gid)
                    if gid and tracking.observation(aligner,obs,kind="NavSatFix",gid=gid,
                                            stamp=msg.header.stamp.sec*10**9+msg.header.stamp.nanosec,
                                            now=self.now_ns(),mono=mono):
                        self.last_rtk_mono=mono
                    return
            except ValueError:
                return
            self.last_rtk_mono = mono
            aligner.observe_rtk(
                obs,
                odom_x=tracking_odom["x"],
                odom_y=tracking_odom["y"],
                odom_yaw=tracking_odom["yaw"],
                slam_degraded=odom_fuser.livo_degraded,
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
            tracking_odom, livo_active = self._active_tracking_odom(mono)
            livo_cloud_fresh = (mono - self.livo_cloud_mono) <= 1.5
            odom_fresh = tracking_odom is not None and (livo_active or (mono - self.last_odom_mono) <= 1.5)
            ext = self.ext_perc_status if (self.ext_perc_status and (mono - self.ext_perc_mono) <= 3.0) else None
            if args.external_scan_fusion and ext is not None:
                scan_sources = [str(s) for s in (ext.get("active_scan_sources") or [])]
                front_live = "front_mid360" in scan_sources
                rear_live = "rear_mid360" in scan_sources
                depth_live = "d435_depth" in scan_sources
                sectors_out = ext.get("d435_sectors_m") if isinstance(ext.get("d435_sectors_m"), dict) else {"left": None, "center": None, "right": None}
                perc_engine = str(ext.get("engine") or "cpp_O3")
            else:
                front_live = (mono - self.front_cloud_mono) <= 1.5
                rear_live = (mono - self.rear_cloud_mono) <= 1.5
                depth_live = (mono - self.depth_mono) <= 1.8
                scan_sources = []
                if front_live:
                    scan_sources.append("front_mid360")
                if rear_live:
                    scan_sources.append("rear_mid360")
                if depth_live:
                    scan_sources.append("d435_depth")
                sectors_out = self.depth_sectors_m if depth_live else {"left": None, "center": None, "right": None}
                perc_engine = str((ext or {}).get("engine") or "python")
            active_cal = self._refresh_active_calibration(mono)
            if active_cal is not None:
                lifecycle = evaluate_calibration_lifecycle(active_cal)
                cal_state = lifecycle["state"]
                cal_rev = lifecycle["revision"]
            else:
                cal_state = args.calibration_state
                cal_rev = None
            resolved_backend = "fast_livo2" if livo_active else (
                "wheel_imu_local" if args.slam_backend == "auto" else args.slam_backend
            )
            data = build_localization_status_payload(
                aligner,
                stamp_ns=self.now_ns(),
                front_fresh=front_live,
                d435_fresh=depth_live if tracking else depth_live or odom_fresh,
                rear_fresh=rear_live,
                odom_pose=tracking_odom,
                slam_backend=resolved_backend,
                calibration_state=cal_state,
                calibration_revision=cal_rev,
                fast_livo2_active=livo_active,
                fast_livo2_cloud_fresh=livo_cloud_fresh,
                active_scan_sources=tuple(scan_sources),
                d435_sectors_m=sectors_out,
                perception_engine=perc_engine,
                slam_degraded=odom_fuser.livo_degraded,
                degeneration_events=odom_fuser.degeneration_events,
            )
            if tracking:
                data["slam_backend"]=tracking.manifest["slam_id"]
                data["fast_livo2_active"]=bool(livo_active and tracking.manifest["slam_id"]=="fast_livo2")
                tracking.annotate(data,aligner,tracking_odom,self.now_ns())
            elif tracking_odom is None:
                data.update(mode="TRACKING_UNAVAILABLE",aligned=False,map_pose=None)
            if (
                args.warm_pose_cache
                and aligner.aligned
                and data.get("map_pose") is not None
                and aligner.pos_std_m <= 0.18
                and aligner.yaw_std_deg <= 3.0
                and self.last_speed_mps <= 0.03
                and (mono - self.last_warm_save_mono) >= 5.0
            ):
                self.last_warm_save_mono = mono
                mp = data["map_pose"]
                try:
                    save_warm_pose_cache(
                        args.warm_pose_cache,
                        map_x=mp["x"],
                        map_y=mp["y"],
                        map_yaw=mp["yaw"],
                        origin_lla=origin_lla,
                    )
                except OSError:
                    pass
            msg = String()
            msg.data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            self.status_pub.publish(msg)

    return SlamGnssBridgeNode()


def _run_ros_bridge(args) -> None:
    import rclpy

    rclpy.init()
    node = _create_ros_bridge_node(args)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


def parse_bridge_args(argv=None):
    import sys as _sys

    raw_argv = list(_sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tracking-manifest",default="",help="Strict single-source vehicle pose with measured GNSS origin")
    p.add_argument("--origin-lla", nargs=3, type=float, default=[52.002120, 4.371850, 2.40],
                   metavar=("LAT", "LON", "ALT"))
    p.add_argument("--odom-topic", default="/edge/perception/pose")
    p.add_argument("--fallback-odom-topic", default="")
    p.add_argument("--republish-pose-topic", default="")
    p.add_argument("--rtk-topic", default="/rtk/gngga")
    p.add_argument("--navsatfix-topic", default="")
    p.add_argument("--prior-map-path", default="")
    p.add_argument("--warm-pose-cache", default="")
    p.add_argument("--slam-backend", default="auto")
    p.add_argument("--livo-odom-topic", default="/aft_mapped_to_init")
    p.add_argument("--livo-cloud-topic", default="/cloud_registered")
    p.add_argument("--fuse-mid360-scan", action="store_true")
    p.add_argument("--external-scan-fusion", action="store_true")
    p.add_argument("--passthrough-when-external", action="store_true")
    p.add_argument("--perception-status-topic", default="/edge/perception/status")
    p.add_argument("--fuse-depth-fallback", action="store_true", default=True)
    p.add_argument("--no-depth-fallback", dest="fuse_depth_fallback", action="store_false")
    p.add_argument("--depth-topic", default="/camera/camera/aligned_depth_to_color/image_raw")
    p.add_argument("--calibration-state", default="uncalibrated_nominal")
    p.add_argument("--front-cloud-topic", default="/livox/lidar_192_168_123_210")
    p.add_argument("--rear-cloud-topic", default="/livox/lidar_192_168_123_211")
    p.add_argument("--passthrough-scan-topic", default="")
    p.add_argument("--scan-out-topic", default="/scan")
    p.add_argument("--scan-frame-id", default="laser_link")
    p.add_argument("--rtk-lever-x", type=float, default=-0.08)
    p.add_argument("--rtk-lever-y", type=float, default=0.0)
    p.add_argument("--min-align-span-m", type=float, default=0.85)
    p.add_argument("--initial-t-map-odom", nargs=3, type=float, default=None)
    p.add_argument("--sim-campus-fixture", action="store_true")
    p.add_argument("--sim-truth-topic", default="/odom")
    p.add_argument("--drifted-odom-out", default="")
    p.add_argument("--sim-drift-x-per-m", type=float, default=0.0)
    p.add_argument("--sim-drift-y-per-m", type=float, default=0.0)
    p.add_argument("--sim-drift-yaw-rad", type=float, default=0.0)
    args = p.parse_args(raw_argv)
    args.origin_lla_explicit = "--origin-lla" in raw_argv
    return args


def create_slam_gnss_bridge_node(argv=None):
    return _create_ros_bridge_node(parse_bridge_args(argv))


def main() -> None:
    _run_ros_bridge(parse_bridge_args())


if __name__ == "__main__":
    main()
