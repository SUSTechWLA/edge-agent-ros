"""Pure stdlib 3D point-cloud and RGB-D depth to 360-deg LaserScan fusion contracts (SDD-095).

Extracted into ``edge_contracts`` so perception bridges and navigation/calibration perimeter
producers share one deterministic geometry codec without cross-plugin runtime coupling or
top-level ``rclpy`` imports.
"""
from __future__ import annotations

import math
import struct
from typing import Iterable, Optional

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
    """Project an uncalibrated/nominal RGB-D depth frame (16UC1 mm or 32FC1 m) into LaserScan bins."""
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
        z_cam = col_depths[max(0, int(len(col_depths) * 0.10))]
        if x < width / 3:
            sectors["left"].append(z_cam)
        elif x < (2 * width) / 3:
            sectors["center"].append(z_cam)
        else:
            sectors["right"].append(z_cam)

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
