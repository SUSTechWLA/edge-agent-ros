"""Bounded in-memory live sensor preview & records fallback for Digital-Twin Cockpit (SDD-071).

Keeps ``console`` strictly within ``stdlib + edge_contracts + ROS`` package boundaries
with zero external image libraries (pure-Python RGB24/BMP & Depth downsamplers).
"""
from __future__ import annotations

import base64
from collections import deque
from datetime import datetime, timezone
import json
import math
import os
import struct
import threading
import time
from typing import Any

from edge_contracts.calibration_registry import (
    DEFAULT_ACTIVE_CALIBRATION_PATH,
    DEFAULT_RECALIBRATION_INTERVAL_DAYS,
    evaluate_calibration_lifecycle,
    load_active_calibration,
    normalize_camera_intrinsics,
    project_calibrated_lidar_to_rgb,
)
from edge_contracts.gnss_enu import parse_rtk_gngga_json
from edge_contracts.mid360_filter import LIVOX_NOISE_TAG_MASK, is_clean_livox_tag
from edge_contracts.spatial_facts import rotation
if __package__:
    from .cockpit_semantics import SemanticObservations
else:
    from cockpit_semantics import SemanticObservations

try:
    import numpy as _np
except ImportError:  # pragma: no cover - pure-stdlib host environments
    _np = None

VALID_SENSORS = frozenset({"d435", "front_mid360", "rear_mid360", "rtk", "imu", "chassis", "scene3d"})
RGBD_CLOUD_TTL_S = 2.5


def encode_rgb24_bmp_base64(width: int, height: int, rgb_bytes: bytes) -> str:
    """Encode a compact RGB24 buffer (top-down) into a standard 24-bit BMP data-URI base64 string."""
    if width <= 0 or height <= 0 or len(rgb_bytes) < width * height * 3:
        return ""
    row_stride = (width * 3 + 3) & ~3
    pad = b"\x00" * (row_stride - width * 3)
    pixel_size = row_stride * height
    file_size = 54 + pixel_size
    header = struct.pack(
        "<2sIHHI IiiHHIIIIII",
        b"BM",
        file_size,
        0,
        0,
        54,
        40,
        width,
        -height,  # top-down DIB so browser renders without vertical flip
        1,
        24,
        0,
        pixel_size,
        2835,
        2835,
        0,
        0,
    )
    rows = bytearray()
    mv = memoryview(rgb_bytes)
    for y in range(height):
        base = y * width * 3
        for x in range(width):
            p = base + x * 3
            # BMP 24-bit stores B, G, R
            rows.extend((mv[p + 2], mv[p + 1], mv[p]))
        if pad:
            rows.extend(pad)
    return base64.b64encode(bytes(header) + bytes(rows)).decode("ascii")


def downsample_rgb_image(
    data: bytes | memoryview,
    *,
    width: int,
    height: int,
    step: int,
    encoding: str,
    max_w: int = 128,
    max_h: int = 96,
) -> dict[str, Any] | None:
    """Downsample a ROS sensor_msgs/Image (rgb8/bgr8/rgba8/bgra8/mono8) into a <40 KB BMP preview."""
    if width <= 0 or height <= 0 or step <= 0 or len(data) < height * step:
        return None
    enc = str(encoding).lower()
    if enc not in ("rgb8", "bgr8", "rgba8", "bgra8", "mono8"):
        return None
    scale = max(width / max_w, height / max_h, 1.0)
    out_w = max(1, int(round(width / scale)))
    out_h = max(1, int(round(height / scale)))
    if _np is not None:
        sy = _np.minimum(height - 1, (_np.arange(out_h, dtype=_np.int64) * height) // out_h)
        sx = _np.minimum(width - 1, (_np.arange(out_w, dtype=_np.int64) * width) // out_w)
        raw_2d = _np.frombuffer(data, dtype=_np.uint8, count=height * step).reshape(height, step)
        rows = raw_2d[sy]
        if enc == "rgb8":
            p = sx * 3
            bgr = _np.stack((rows[:, p + 2], rows[:, p + 1], rows[:, p]), axis=2)
        elif enc == "bgr8":
            p = sx * 3
            bgr = _np.stack((rows[:, p], rows[:, p + 1], rows[:, p + 2]), axis=2)
        elif enc == "rgba8":
            p = sx * 4
            bgr = _np.stack((rows[:, p + 2], rows[:, p + 1], rows[:, p]), axis=2)
        elif enc == "bgra8":
            p = sx * 4
            bgr = _np.stack((rows[:, p], rows[:, p + 1], rows[:, p + 2]), axis=2)
        else:
            v = rows[:, sx]
            bgr = _np.stack((v, v, v), axis=2)
        row_bytes = out_w * 3
        row_stride = (row_bytes + 3) & ~3
        pixel_size = row_stride * out_h
        header = struct.pack(
            "<2sIHHI IiiHHIIIIII",
            b"BM", 54 + pixel_size, 0, 0, 54, 40, out_w, -out_h, 1, 24, 0, pixel_size, 2835, 2835, 0, 0,
        )
        if row_stride == row_bytes:
            body = _np.ascontiguousarray(bgr, dtype=_np.uint8).tobytes()
        else:
            padded = _np.zeros((out_h, row_stride), dtype=_np.uint8)
            padded[:, :row_bytes] = bgr.reshape(out_h, row_bytes)
            body = padded.tobytes()
        return {
            "width": out_w,
            "height": out_h,
            "source_width": width,
            "source_height": height,
            "encoding": encoding,
            "bmp_base64": base64.b64encode(header + body).decode("ascii"),
        }
    mv = memoryview(data)
    rgb = bytearray(out_w * out_h * 3)
    idx = 0
    for oy in range(out_h):
        sy = min(height - 1, int(oy * height / out_h))
        row_off = sy * step
        for ox in range(out_w):
            sx = min(width - 1, int(ox * width / out_w))
            if enc == "rgb8":
                p = row_off + sx * 3
                r, g, b = mv[p], mv[p + 1], mv[p + 2]
            elif enc == "bgr8":
                p = row_off + sx * 3
                b, g, r = mv[p], mv[p + 1], mv[p + 2]
            elif enc == "rgba8":
                p = row_off + sx * 4
                r, g, b = mv[p], mv[p + 1], mv[p + 2]
            elif enc == "bgra8":
                p = row_off + sx * 4
                b, g, r = mv[p], mv[p + 1], mv[p + 2]
            else:
                v = mv[row_off + sx]
                r = g = b = v
            rgb[idx] = r
            rgb[idx + 1] = g
            rgb[idx + 2] = b
            idx += 3
    b64 = encode_rgb24_bmp_base64(out_w, out_h, bytes(rgb))
    return {
        "width": out_w,
        "height": out_h,
        "source_width": width,
        "source_height": height,
        "encoding": encoding,
        "bmp_base64": b64,
    }


def downsample_depth_image(
    data: bytes | memoryview,
    *,
    width: int,
    height: int,
    step: int,
    encoding: str,
    grid_w: int = 80,
    grid_h: int = 60,
    reject_flying_pixels: bool = True,
) -> dict[str, Any] | None:
    """Downsample 16UC1 (mm) or 32FC1 (m) depth with 3x3 spatial median & flying-pixel rejection (SDD-071 AC-16)."""
    if width <= 0 or height <= 0 or step <= 0 or len(data) < height * step:
        return None
    enc = str(encoding).lower()
    if enc not in ("16uc1", "mono16", "32fc1"):
        return None
    use_3x3 = reject_flying_pixels and width >= 3 and height >= 3
    if _np is not None:
        sy = ((_np.arange(grid_h, dtype=_np.float64) + 0.5) * height / grid_h).astype(_np.int64)
        sx = ((_np.arange(grid_w, dtype=_np.float64) + 0.5) * width / grid_w).astype(_np.int64)
        if use_3x3:
            sy = _np.clip(sy, 1, height - 2)
            sx = _np.clip(sx, 1, width - 2)
        else:
            sy = _np.minimum(height - 1, sy)
            sx = _np.minimum(width - 1, sx)
        raw_2d = _np.frombuffer(data, dtype=_np.uint8, count=height * step).reshape(height, step)
        if enc in ("16uc1", "mono16"):
            img = raw_2d[:, : width * 2].copy().view("<u2").reshape(height, width).astype(_np.float32)
        else:
            raw_f = raw_2d[:, : width * 4].copy().view("<f4").reshape(height, width)
            img = _np.where(_np.isfinite(raw_f), raw_f * 1000.0, 0.0).astype(_np.float32)

        if use_3x3:
            # Vectorized 3x3 neighborhood spatial median + depth discontinuity flying-pixel rejection.
            patches = _np.stack(
                [img[_np.ix_(sy + dy, sx + dx)] for dy in (-1, 0, 1) for dx in (-1, 0, 1)],
                axis=0,
            )
            valid = (patches >= 120.0) & (patches <= 8000.0)
            valid_cnt = _np.sum(valid, axis=0)
            high_sentinel = 1e6
            sorted_hi = _np.sort(_np.where(valid, patches, high_sentinel), axis=0)
            med_idx = _np.clip(valid_cnt // 2, 0, 8)
            gy_i, gx_i = _np.ogrid[:grid_h, :grid_w]
            med = sorted_hi[med_idx, gy_i, gx_i]
            p_min = sorted_hi[0]
            p_max = sorted_hi[_np.clip(valid_cnt - 1, 0, 8), gy_i, gx_i]
            center_raw = patches[4]
            max_jump = _np.maximum(180.0, 0.14 * med)
            spike_tol = _np.maximum(55.0, 0.045 * med)
            keep = (valid_cnt >= 5) & ((p_max - p_min) <= max_jump) & (_np.abs(center_raw - med) <= spike_tol)
            mm_arr = _np.where(keep, _np.rint(med), 0).astype(_np.int32)
        else:
            sampled = img[_np.ix_(sy, sx)]
            valid = (sampled >= 120.0) & (sampled <= 8000.0)
            mm_arr = _np.where(valid, _np.rint(sampled), 0).astype(_np.int32)

        ry_idx = _np.minimum(2, (_np.arange(grid_h) * 3) // grid_h)
        rx_idx = _np.minimum(2, (_np.arange(grid_w) * 3) // grid_w)
        sectors_3x3: list[list[float | None]] = []
        for r in range(3):
            row_summary: list[float | None] = []
            rmask = ry_idx == r
            for c in range(3):
                sub = mm_arr[rmask][:, rx_idx == c]
                pos = sub[sub > 0]
                if pos.size:
                    pos.sort()
                    row_summary.append(round(float(pos[max(0, int(pos.size * 0.15))]) * 0.001, 2))
                else:
                    row_summary.append(None)
            sectors_3x3.append(row_summary)
        mid_row = sectors_3x3[1]
        return {
            "grid_w": grid_w,
            "grid_h": grid_h,
            "source_width": width,
            "source_height": height,
            "cells_mm": mm_arr.ravel().tolist(),
            "matrix_3x3_m": sectors_3x3,
            "sectors_m": {"left": mid_row[0], "center": mid_row[1], "right": mid_row[2]},
        }
    mv = memoryview(data)

    def _read_mm(px: int, py: int) -> int:
        row_off = py * step
        if enc in ("16uc1", "mono16"):
            p = row_off + px * 2
            if p + 2 <= len(mv):
                raw = struct.unpack_from("<H", mv, p)[0]
                if 120 <= raw <= 8000:
                    return int(raw)
        else:
            p = row_off + px * 4
            if p + 4 <= len(mv):
                val = struct.unpack_from("<f", mv, p)[0]
                if math.isfinite(val) and 0.12 <= val <= 8.0:
                    return int(round(val * 1000.0))
        return 0

    cells_mm: list[int] = []
    grid_3x3: list[list[list[float]]] = [[[], [], []] for _ in range(3)]
    for gy in range(grid_h):
        sy_i = int((gy + 0.5) * height / grid_h)
        sy_i = max(1, min(height - 2, sy_i)) if use_3x3 else min(height - 1, sy_i)
        ry = min(2, int(gy * 3 / grid_h))
        for gx in range(grid_w):
            sx_i = int((gx + 0.5) * width / grid_w)
            sx_i = max(1, min(width - 2, sx_i)) if use_3x3 else min(width - 1, sx_i)
            rx = min(2, int(gx * 3 / grid_w))
            if use_3x3:
                vals_patch = []
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        v = _read_mm(sx_i + dx, sy_i + dy)
                        if v > 0:
                            vals_patch.append(v)
                if len(vals_patch) >= 5:
                    center_mm = _read_mm(sx_i, sy_i)
                    vals_patch.sort()
                    med_mm = vals_patch[len(vals_patch) // 2]
                    if ((vals_patch[-1] - vals_patch[0]) <= max(180.0, 0.14 * med_mm)
                            and abs(center_mm - med_mm) <= max(55.0, 0.045 * med_mm)):
                        mm_val = med_mm
                    else:
                        mm_val = 0
                else:
                    mm_val = 0
            else:
                mm_val = _read_mm(sx_i, sy_i)
            cells_mm.append(mm_val)
            if mm_val > 0:
                grid_3x3[ry][rx].append(mm_val * 0.001)

    sectors_3x3: list[list[float | None]] = []
    for r in range(3):
        row_summary: list[float | None] = []
        for c in range(3):
            vals = sorted(grid_3x3[r][c])
            row_summary.append(round(vals[max(0, int(len(vals) * 0.15))], 2) if vals else None)
        sectors_3x3.append(row_summary)

    mid_row = sectors_3x3[1]
    return {
        "grid_w": grid_w,
        "grid_h": grid_h,
        "source_width": width,
        "source_height": height,
        "cells_mm": cells_mm,
        "matrix_3x3_m": sectors_3x3,
        "sectors_m": {"left": mid_row[0], "center": mid_row[1], "right": mid_row[2]},
    }


def _coprime_select(items: list[Any], limit: int) -> list[Any]:
    """Select up to `limit` items using a coprime golden-ratio stride to eliminate scanline/ring aliasing."""
    n = len(items)
    if n <= limit or limit <= 0:
        return items[: max(0, limit)]
    stride = max(1, int(round(n * 0.6180339887498949)))
    while math.gcd(stride, n) != 1:
        stride += 1
    return [items[(i * stride) % n] for i in range(limit)]


def _in_forward_target_corridor(bx: float, by: float, bz: float) -> bool:
    """Return True for forward calibration/near-obstacle corridor voxels prioritized over walls/floor."""
    return 0.40 <= bx <= 4.0 and abs(by) <= 1.05 and 0.04 <= bz <= 1.45


def _voxel_hash_select(
    voxels: dict[tuple[int, int, int], list[float]],
    limit: int,
) -> list[list[float]]:
    """Deterministic spatial voxel-hash selection prioritizing the forward target corridor."""
    if not voxels or limit <= 0:
        return []
    ranked = [
        (
            0 if _in_forward_target_corridor(pt[0], pt[1], pt[2]) else 1,
            ((kx * 73856093) ^ (ky * 19349663) ^ (kz * 83492791)) & 0xFFFF,
            pt,
        )
        for (kx, ky, kz), pt in voxels.items()
    ]
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [pt for _, _, pt in ranked[:limit]]


def stratified_downsample_3d(
    pts_raw: list[tuple[float, float, float]],
    *,
    max_points: int = 3200,
    voxel_m: float = 0.05,
) -> list[list[float]]:
    """Preserve uniform 3D spatial coverage via true voxel centroids and deterministic spatial hashing."""
    if not pts_raw:
        return []
    inv = 1.0 / max(0.01, voxel_m)
    accum: dict[tuple[int, int, int], list[float]] = {}
    for bx, by, bz in pts_raw:
        key = (int(math.floor(bx * inv)), int(math.floor(by * inv)), int(math.floor(bz * inv)))
        entry = accum.get(key)
        if entry is None:
            accum[key] = [bx, by, bz, 1.0]
        else:
            entry[0] += bx
            entry[1] += by
            entry[2] += bz
            entry[3] += 1.0
    voxels = {
        k: [round(v[0] / v[3], 3), round(v[1] / v[3], 3), round(v[2] / v[3], 3)]
        for k, v in accum.items()
    }
    return _voxel_hash_select(voxels, max_points)


def encode_points_3d_i16_b64(pts_xyz: list[list[float]]) -> str:
    """Pack 3D [x, y, z] meter coordinates as compact little-endian int16 millimeters (6 bytes/pt)."""
    if not pts_xyz:
        return ""
    buf = bytearray(len(pts_xyz) * 6)
    off = 0
    for pt in pts_xyz:
        xm = max(-32760, min(32760, int(round(pt[0] * 1000.0))))
        ym = max(-32760, min(32760, int(round(pt[1] * 1000.0))))
        zm = max(-32760, min(32760, int(round(pt[2] * 1000.0))))
        struct.pack_into("<hhh", buf, off, xm, ym, zm)
        off += 6
    return base64.b64encode(bytes(buf)).decode("ascii")


def encode_tagged_points_3d_i16_b64(pts_xyzs: list[list[float | int]]) -> str:
    """Pack [x, y, z, srcCode] into little-endian int16 (8 bytes/pt) for multi-source 3D rendering."""
    if not pts_xyzs:
        return ""
    if _np is not None:
        arr = _np.empty((len(pts_xyzs), 4), dtype=_np.float64)
        for i, pt in enumerate(pts_xyzs):
            arr[i, 0] = pt[0]
            arr[i, 1] = pt[1]
            arr[i, 2] = pt[2]
            arr[i, 3] = pt[3] if len(pt) >= 4 else 0
        out = _np.empty((len(pts_xyzs), 4), dtype="<i2")
        out[:, :3] = _np.clip(_np.rint(arr[:, :3] * 1000.0), -32760, 32760).astype("<i2")
        out[:, 3] = arr[:, 3].astype("<i2")
        return base64.b64encode(out.tobytes()).decode("ascii")
    buf = bytearray(len(pts_xyzs) * 8)
    off = 0
    for pt in pts_xyzs:
        xm = max(-32760, min(32760, int(round(float(pt[0]) * 1000.0))))
        ym = max(-32760, min(32760, int(round(float(pt[1]) * 1000.0))))
        zm = max(-32760, min(32760, int(round(float(pt[2]) * 1000.0))))
        sc = int(pt[3]) if len(pt) >= 4 else 0
        struct.pack_into("<hhhh", buf, off, xm, ym, zm, sc)
        off += 8
    return base64.b64encode(bytes(buf)).decode("ascii")


def registered_cloud_preview(msg: Any, matrix: tuple, *, lidar_color: bool = False) -> dict | None:
    """Read XYZ and optional packed RGB from the same sampled PointCloud2 records."""
    width, height = msg.width, msg.height
    step, row_step = msg.point_step, msg.row_step
    raw = memoryview(msg.data).cast("B")
    if (min(width, height, step) <= 0 or row_step < width * step or
            len(raw) != height * row_step or len(raw) > 32 * 1024 * 1024):
        return None
    order = ">" if msg.is_bigendian else "<"
    axes = {}
    colors = {}
    extra_offsets = {}
    axis_bytes = set()
    for field in msg.fields:
        if field.name in ("x", "y", "z"):
            fmt = {7: "f", 8: "d"}.get(field.datatype)
            if not fmt or field.count != 1 or field.name in axes:
                return None
            reader = struct.Struct(order + fmt)
            occupied = range(field.offset, field.offset + reader.size)
            if not 0 <= field.offset <= step - reader.size or not axis_bytes.isdisjoint(occupied):
                return None
            axis_bytes.update(occupied)
            axes[field.name] = (field.offset, reader.unpack_from)
        elif (field.name in ("rgb", "rgba") and field.count == 1 and
              field.datatype in (6, 7) and 0 <= field.offset <= step - 4):
            colors[field.name] = field.offset if field.name not in colors else None
        elif lidar_color and field.name in ("lidar_id", "u", "v") and field.count == 1:
            datatype, size = (2, 1) if field.name == "lidar_id" else (4, 2)
            if field.datatype == datatype and 0 <= field.offset <= step - size:
                extra_offsets[field.name] = field.offset if field.name not in extra_offsets else None
    if len(axes) != 3:
        return None
    readers = [axes[axis] for axis in ("x", "y", "z")]
    rgb_offset = colors.get("rgb", colors.get("rgba"))
    if rgb_offset is not None and not axis_bytes.isdisjoint(range(rgb_offset, rgb_offset + 4)):
        rgb_offset = None
    if lidar_color and rgb_offset is None:
        return None
    read_packed = struct.Struct(order + "I").unpack_from
    valid = []
    total = width * height
    for index in range(0, total, max(1, math.ceil(total / 4096))):
        row, col = divmod(index, width)
        offset = row * row_step + col * step
        x, y, z = (read(raw, offset + start)[0] for start, read in readers)
        if (x == 0 and y == 0 and z == 0) or not all(math.isfinite(v) for v in (x, y, z)):
            continue
        point = [a*x + b*y + c*z + t for a, b, c, t in matrix]
        if not all(math.isfinite(v) and abs(v) <= 32.76 for v in point):
            continue
        rgb = read_packed(raw, offset + rgb_offset)[0] if rgb_offset is not None else None
        valid.append((point, rgb, offset))
    if not valid:
        return None
    selected = _coprime_select(valid, 3072 if lidar_color else 768)
    xyz = [record[0] for record in selected]
    rgb_bytes = bytearray()
    if rgb_offset is not None:
        for _, value, _ in selected:
            rgb_bytes.extend(((value >> 16) & 255, (value >> 8) & 255, value & 255))
    preview = {"count": len(xyz), "xyz_mm_b64": encode_points_3d_i16_b64(xyz),
               "rgb8_b64": base64.b64encode(rgb_bytes).decode("ascii")}
    if lidar_color:
        used = axis_bytes | set(range(rgb_offset, rgb_offset + 4))
        for name, size in (("lidar_id", 1), ("u", 2), ("v", 2)):
            offset = extra_offsets.get(name)
            if offset is not None:
                area = range(offset, offset + size)
                if used.isdisjoint(area):
                    used.update(area)
                else:
                    extra_offsets[name] = None
        lidar_id = extra_offsets.get("lidar_id")
        if lidar_id is not None:
            ids = bytes(raw[offset + lidar_id] for _, _, offset in selected)
            preview["lidar_id_b64"] = base64.b64encode(ids).decode("ascii")
        u, v = extra_offsets.get("u"), extra_offsets.get("v")
        if u is not None and v is not None:
            uint16 = struct.Struct(order + "H").unpack_from
            uv = bytearray()
            for _, _, offset in selected:
                uv.extend(struct.pack("<HH", uint16(raw, offset + u)[0], uint16(raw, offset + v)[0]))
            preview["pixel_uv_b64"] = base64.b64encode(uv).decode("ascii")
    return preview


def summarize_pointcloud_polar(
    msg: Any,
    *,
    num_bins: int = 120,
    max_range_m: float = 12.0,
    pitch_rad: float = 0.0,
    yaw_rad: float = 0.0,
    mount_xyz: tuple[float, float, float] = (0.0, 0.0, 0.22),
    max_3d_points: int = 3200,
) -> dict[str, Any]:
    """Project a 3D PointCloud2 or CustomMsg into polar bins and high-density 3D base_link points."""
    bins = [None] * num_bins
    pts_3d_raw: list[tuple[float, float, float]] = []
    pts_sensor_raw: list[tuple[float, float, float]] = []
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    cy, sy = math.cos(yaw_rad), math.sin(yaw_rad)
    mx, my, mz = mount_xyz
    count = 0

    def _accumulate(px: float, py: float, pz: float, tag: int = 0) -> None:
        nonlocal count
        if tag and not is_clean_livox_tag(tag):
            return
        if px == 0.0 and py == 0.0 and pz == 0.0:
            return
        # Apply pitch then yaw into body frame
        x1 = cp * px + sp * pz
        z1 = -sp * px + cp * pz
        bx = cy * x1 - sy * py + mx
        by = sy * x1 + cy * py + my
        bz = z1 + mz
        dist = math.hypot(bx - mx, by - my)
        if not (0.16 <= dist <= max_range_m):
            return
        # Reject self-body chassis/mast reflections
        if -0.25 <= bx <= 0.25 and -0.18 <= by <= 0.18 and bz <= 0.42:
            return
        if -0.15 <= bz <= 2.75:
            pts_3d_raw.append((bx, by, bz))
            if len(pts_sensor_raw) < 6000:
                pts_sensor_raw.append((px, py, pz))
        # Only genuine above-ground obstacle heights enter 2D polar clearance bins
        if not (0.08 <= bz <= 1.45):
            return
        count += 1
        ang = math.atan2(by - my, bx - mx)
        idx = int(((ang + math.pi) / (2.0 * math.pi)) * num_bins) % num_bins
        cur = bins[idx]
        if cur is None or dist < cur:
            bins[idx] = round(dist, 2)

    max_inspect = 20000
    if hasattr(msg, "points"):
        pts = msg.points
        total = len(pts)
        if total <= max_inspect:
            for p in pts:
                if all(math.isfinite(v) for v in (p.x, p.y, p.z)):
                    _accumulate(float(p.x), float(p.y), float(p.z), int(getattr(p, "tag", 0)))
        elif total > 0:
            stride = max(1, int(round(total * 0.6180339887498949)))
            while math.gcd(stride, total) != 1:
                stride += 1
            for i in range(max_inspect):
                p = pts[(i * stride) % total]
                if all(math.isfinite(v) for v in (p.x, p.y, p.z)):
                    _accumulate(float(p.x), float(p.y), float(p.z), int(getattr(p, "tag", 0)))
    elif hasattr(msg, "fields") and hasattr(msg, "data"):
        offsets = {f.name: (int(f.offset), int(f.datatype)) for f in msg.fields}
        pstep = int(msg.point_step)
        is_big = bool(getattr(msg, "is_bigendian", False))
        if (_np is not None and not is_big and {"x", "y", "z"} <= set(offsets) and pstep >= 12
                and all(offsets[k][1] == 7 for k in ("x", "y", "z"))):
            ox, oy, oz = offsets["x"][0], offsets["y"][0], offsets["z"][0]
            otag = offsets["tag"][0] if ("tag" in offsets and offsets["tag"][1] in (1, 2)) else -1
            raw_len = len(msg.data)
            total = raw_len // pstep
            if total > 0:
                names = ["x", "y", "z"]
                fmts = ["<f4", "<f4", "<f4"]
                offs = [ox, oy, oz]
                if otag >= 0:
                    names.append("tag")
                    fmts.append("u1")
                    offs.append(otag)
                dt = _np.dtype({"names": names, "formats": fmts, "offsets": offs, "itemsize": pstep})
                arr = _np.frombuffer(msg.data, dtype=dt, count=total)
                if total > max_inspect:
                    stride = max(1, int(round(total * 0.6180339887498949)))
                    while math.gcd(stride, total) != 1:
                        stride += 1
                    idx = (_np.arange(max_inspect, dtype=_np.int64) * stride) % total
                    arr = arr[idx]
                px = arr["x"].astype(_np.float64, copy=False)
                py = arr["y"].astype(_np.float64, copy=False)
                pz = arr["z"].astype(_np.float64, copy=False)
                valid = _np.isfinite(px) & _np.isfinite(py) & _np.isfinite(pz) & ((px != 0.0) | (py != 0.0) | (pz != 0.0))
                if otag >= 0:
                    valid &= (arr["tag"] & LIVOX_NOISE_TAG_MASK) == 0
                px, py, pz = px[valid], py[valid], pz[valid]
                x1 = cp * px + sp * pz
                z1 = -sp * px + cp * pz
                bx = cy * x1 - sy * py + mx
                by = sy * x1 + cy * py + my
                bz = z1 + mz
                dist = _np.hypot(bx - mx, by - my)
                in_rng = (dist >= 0.16) & (dist <= max_range_m)
                not_self = ~((bx >= -0.25) & (bx <= 0.25) & (by >= -0.18) & (by <= 0.18) & (bz <= 0.42))
                keep = in_rng & not_self
                bx, by, bz, dist = bx[keep], by[keep], bz[keep], dist[keep]
                px_k, py_k, pz_k = px[keep], py[keep], pz[keep]
                vis = (bz >= -0.15) & (bz <= 2.75)
                if _np.any(vis):
                    bx_v, by_v, bz_v = bx[vis], by[vis], bz[vis]
                    inv = 1.0 / 0.03
                    vx = _np.floor(bx_v * inv).astype(_np.int64)
                    vy = _np.floor(by_v * inv).astype(_np.int64)
                    vz = _np.floor(bz_v * inv).astype(_np.int64)
                    bias = 1 << 20
                    vkeys = ((vx + bias) << 42) | ((vy + bias) << 21) | (vz + bias)
                    _, first_idx, inv_idx, counts = _np.unique(
                        vkeys, return_index=True, return_inverse=True, return_counts=True
                    )
                    n_vox = counts.size
                    cx_v = _np.bincount(inv_idx, weights=bx_v, minlength=n_vox) / counts
                    cy_v = _np.bincount(inv_idx, weights=by_v, minlength=n_vox) / counts
                    cz_v = _np.bincount(inv_idx, weights=bz_v, minlength=n_vox) / counts
                    vxh = vx[first_idx]
                    vyh = vy[first_idx]
                    vzh = vz[first_idx]
                    vhash = ((vxh * 73856093) ^ (vyh * 19349663) ^ (vzh * 83492791)) & 0xFFFF
                    in_corridor = (
                        (cx_v >= 0.40) & (cx_v <= 4.0) & (_np.abs(cy_v) <= 1.05) & (cz_v >= 0.04) & (cz_v <= 1.45)
                    )
                    priority = _np.where(in_corridor, vhash, vhash + 0x10000)
                    order = _np.argsort(priority, kind="stable")[:max_3d_points]
                    pts_hi = [
                        [round(float(cx_v[i]), 3), round(float(cy_v[i]), 3), round(float(cz_v[i]), 3)]
                        for i in order
                    ]
                    sn = min(6000, int(px_k[vis].size))
                    if sn > 0:
                        pxs, pys, pzs = px_k[vis][:sn], py_k[vis][:sn], pz_k[vis][:sn]
                        pts_sensor_raw = list(zip(pxs.tolist(), pys.tolist(), pzs.tolist()))
                else:
                    pts_hi = []
                obs = (bz >= 0.08) & (bz <= 1.45)
                count = int(_np.count_nonzero(obs))
                if count > 0:
                    ang = _np.arctan2(by[obs] - my, bx[obs] - mx)
                    bidx = (_np.floor(((ang + math.pi) / (2.0 * math.pi)) * num_bins).astype(_np.int64)) % num_bins
                    min_bins = _np.full(num_bins, _np.inf, dtype=_np.float64)
                    _np.minimum.at(min_bins, bidx, dist[obs])
                    bins = [round(float(v), 2) if math.isfinite(v) else None for v in min_bins]
                pts_compat = [[round(p[0], 2), round(p[1], 2), round(p[2], 2)] for p in _coprime_select(pts_hi, min(600, max_3d_points))]
                valid_bins = [v for v in bins if v is not None]
                return {
                    "num_bins": num_bins,
                    "bins_m": bins,
                    "range_max_m": max_range_m,
                    "valid_points": count,
                    "nearest_m": min(valid_bins) if valid_bins else None,
                    "points_3d": pts_compat,
                    "points_3d_count": len(pts_hi),
                    "points_3d_b64": encode_points_3d_i16_b64(pts_hi),
                    "_pts_hi": pts_hi,
                    "_pts_sensor": pts_sensor_raw,
                }
        if {"x", "y", "z"} <= set(offsets) and pstep >= 12:
            endian = ">" if getattr(msg, "is_bigendian", False) else "<"
            ox, oy, oz = offsets["x"][0], offsets["y"][0], offsets["z"][0]
            otag = offsets["tag"][0] if ("tag" in offsets and offsets["tag"][1] in (1, 2)) else -1
            mv = memoryview(msg.data)
            total = len(mv) // pstep
            if total <= max_inspect:
                for idx in range(total):
                    base = idx * pstep
                    px = struct.unpack_from(endian + "f", mv, base + ox)[0]
                    py = struct.unpack_from(endian + "f", mv, base + oy)[0]
                    pz = struct.unpack_from(endian + "f", mv, base + oz)[0]
                    if math.isfinite(px) and math.isfinite(py) and math.isfinite(pz):
                        _accumulate(px, py, pz, mv[base + otag] if otag >= 0 else 0)
            elif total > 0:
                stride = max(1, int(round(total * 0.6180339887498949)))
                while math.gcd(stride, total) != 1:
                    stride += 1
                for i in range(max_inspect):
                    base = ((i * stride) % total) * pstep
                    px = struct.unpack_from(endian + "f", mv, base + ox)[0]
                    py = struct.unpack_from(endian + "f", mv, base + oy)[0]
                    pz = struct.unpack_from(endian + "f", mv, base + oz)[0]
                    if math.isfinite(px) and math.isfinite(py) and math.isfinite(pz):
                        _accumulate(px, py, pz, mv[base + otag] if otag >= 0 else 0)

    pts_hi = stratified_downsample_3d(pts_3d_raw, max_points=max_3d_points, voxel_m=0.03)
    pts_compat = [[round(p[0], 2), round(p[1], 2), round(p[2], 2)] for p in _coprime_select(pts_hi, min(600, max_3d_points))]

    valid = [v for v in bins if v is not None]
    return {
        "num_bins": num_bins,
        "bins_m": bins,
        "range_max_m": max_range_m,
        "valid_points": count,
        "nearest_m": min(valid) if valid else None,
        "points_3d": pts_compat,
        "points_3d_count": len(pts_hi),
        "points_3d_b64": encode_points_3d_i16_b64(pts_hi),
        "_pts_hi": pts_hi,
        "_pts_sensor": pts_sensor_raw,
    }


def backproject_depth_points_3d(
    depth_summary: dict[str, Any] | None,
    *,
    mount_xyz: tuple[float, float, float] = (0.225, 0.0, 0.165),
    hfov_deg: float = 86.0,
    vfov_deg: float = 57.0,
    max_points: int = 1500,
    min_range_mm: int = 200,
    max_range_mm: int = 2800,
) -> list[list[float]]:
    """Back-project filtered D435 depth grid within its high-precision near-field [0.20, 2.80] m."""
    if not depth_summary:
        return []
    gw = int(depth_summary.get("grid_w") or 0)
    gh = int(depth_summary.get("grid_h") or 0)
    cells = depth_summary.get("cells_mm") or []
    if gw <= 0 or gh <= 0 or len(cells) < gw * gh:
        return []
    mx, my, mz = mount_xyz
    tan_h = math.tan(math.radians(hfov_deg * 0.5))
    tan_v = math.tan(math.radians(vfov_deg * 0.5))
    pts_raw: list[tuple[float, float, float]] = []
    for gy in range(1, gh - 1):
        ny = 0.5 - ((gy + 0.5) / gh)
        for gx in range(1, gw - 1):
            mm = cells[gy * gw + gx]
            if not mm or mm < min_range_mm or mm > max_range_mm:
                continue
            z_cam = mm * 0.001
            nx = 0.5 - ((gx + 0.5) / gw)  # +Y left in ROS base_link
            bx = mx + z_cam
            by = my + nx * 2.0 * tan_h * z_cam
            bz = mz + ny * 2.0 * tan_v * z_cam
            if -0.04 <= bz <= 2.10:
                pts_raw.append((bx, by, bz))
    return stratified_downsample_3d(pts_raw, max_points=max_points, voxel_m=0.045)


def build_live_records_fallback(observer: Any) -> dict[str, Any]:
    """Return a clean HTTP 200 manifest for field-review.html when no archived task record exists yet."""
    snap = observer.snapshot()
    cockpit = observer.cockpit.summary(snap) if hasattr(observer, "cockpit") else {}
    recent_page = observer.history.page(None, None, 12, {})
    events = []
    for ev in reversed(recent_page.get("events", [])):
        utc_val = ev.get("utc")
        utc_iso = (
            datetime.fromtimestamp(utc_val, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            if isinstance(utc_val, (int, float))
            else str(utc_val or "")
        )
        events.append(
            {
                "phase": str(ev.get("kind") or "现场状态"),
                "title": str(ev.get("kind") or "实时事件"),
                "detail": str(ev.get("detail") or ev.get("source") or ""),
                "utc": utc_iso,
                "source": {"module": str(ev.get("source") or "edge_console")},
            }
        )
    cal_label = "未精标定 · 标称外参实时融合" if cockpit.get("calibration_state") != "calibrated" else "已精标定外参融合"
    return {
        "schema_version": 1,
        "live_fallback": True,
        "robot_id": snap.get("robot_id", "edge-rover"),
        "environment": snap.get("environment", "hardware"),
        "calibration_state": cockpit.get("calibration_state", "uncalibrated_nominal"),
        "summary": f"当前尚无历史录制包 · 已自动切换至实时本体感知与局部融合地图（{cal_label}）",
        "runs": [],
        "events": events,
    }


class CockpitStreamHub:
    """Thread-safe sidecar attached to Observer for live RGB/Depth/LiDAR/RTK/Battery HUD streams."""

    def __init__(self, node: Any) -> None:
        self._node = node
        default_topic = ("/sdd058/semantic/observation" if getattr(node, "environment", "") == "simulation"
                         else "/edge/semantic/observation")
        self._semantics = SemanticObservations(os.environ.get("EDGE_SURVEY_SEMANTIC_TOPIC") or default_topic)
        self._lock = threading.RLock()
        self._rgb: dict[str, Any] | None = None
        self._rgb_topic = ""
        self._rgb_mono = 0.0
        self._depth: dict[str, Any] | None = None
        self._depth_topic = ""
        self._depth_mono = 0.0
        self._body_frame = getattr(node, "base_frame", os.getenv("EDGE_BASE_FRAME", "base_link"))
        self._registered_clouds = {}
        self._cloud_topics = {"rgbd_cloud": "", "colored_lidar_cloud": os.getenv("EDGE_COLORED_LIDAR_TOPIC", "")}
        self._color_image_topic = os.getenv("EDGE_LIDAR_COLOR_IMAGE_TOPIC", "")
        self._color_images = deque(maxlen=4)
        self._matched_lidar = None
        self._cloud_epoch = 0
        self._rgbd_tf = None
        self._rgbd_listener = None
        self._front_lidar: dict[str, Any] | None = None
        self._front_lidar_topic = os.environ.get("EDGE_FRONT_CLOUD_TOPIC", "/livox/lidar_192_168_123_210")
        self._front_lidar_mono = 0.0
        self._rear_lidar: dict[str, Any] | None = None
        self._rear_lidar_topic = os.environ.get("EDGE_REAR_CLOUD_TOPIC", "/livox/lidar_192_168_123_211")
        self._rear_lidar_mono = 0.0
        self._loc_status: dict[str, Any] | None = None
        self._loc_mono = 0.0
        self._lidar_quality: dict[str, Any] | None = None
        self._lidar_quality_mono = 0.0
        self._rtk: dict[str, Any] | None = None
        self._rtk_mono = 0.0
        self._battery: dict[str, Any] | None = None
        self._battery_mono = 0.0
        self._active_cal_path = os.environ.get("EDGE_ACTIVE_CALIBRATION_PATH", DEFAULT_ACTIVE_CALIBRATION_PATH)
        try:
            self._recal_interval_days = float(
                os.environ.get("EDGE_RECALIBRATION_INTERVAL_DAYS", str(DEFAULT_RECALIBRATION_INTERVAL_DAYS))
            )
        except ValueError:
            self._recal_interval_days = DEFAULT_RECALIBRATION_INTERVAL_DAYS
        self._active_cal: dict[str, Any] | None = None
        self._active_cal_stat: tuple[int, int] | None = None
        self._active_cal_check_mono = 0.0
        self._camera_info: dict[str, Any] | None = None
        self._camera_info_topic = ""
        self._rgb_raw: dict[str, Any] | None = None
        self._depth_raw: dict[str, Any] | None = None
        self._front_lidar_sensor: dict[str, Any] | None = None
        self._front_rosette_ring: deque[tuple[float, list[list[float]]]] = deque(maxlen=4)
        self._rear_rosette_ring: deque[tuple[float, list[list[float]]]] = deque(maxlen=4)
        self._front_static_voxels: dict[tuple[int, int, int], list[float]] = {}
        self._rear_static_voxels: dict[tuple[int, int, int], list[float]] = {}
        self._front_sensor_voxels: dict[tuple[int, int, int], list[float]] = {}
        self._front_static_frames = 0
        self._rear_static_frames = 0
        self._front_sensor_frames = 0
        self._front_stable_cache: list[list[float]] | None = None
        self._rear_stable_cache: list[list[float]] | None = None
        self._front_parse_mono = 0.0
        self._rear_parse_mono = 0.0
        self._front_voxel_mono = 0.0
        self._rear_voxel_mono = 0.0
        self._depth_ema_disp: list[float] = []
        self._depth_ema_hits: list[int] = []
        self._depth_ema_miss: list[int] = []
        self._depth_ema_frames = 0
        self._depth_stable_grid: dict[str, Any] | None = None
        self._stationary_state = True
        self._stationary_anchor_pose: tuple[float, float, float] | None = None
        self._cal_colored_lidar: tuple[float, dict[str, Any], dict[str, Any] | None] | None = None
        self._cal_fusion_mono = 0.0
        self._use_cpp_viz = os.environ.get("EDGE_USE_CPP_VIZ", "0") == "1"
        self._cpp_viz_topic = os.environ.get("EDGE_CPP_VIZ_TOPIC", "/edge/perception/viz_preview")
        self._cpp_viz: tuple[float, dict[str, Any]] | None = None
        self._cpp_viz_shm_ref: tuple[float, str, int] | None = None
        self._cpp_viz_shm_seq: int = -1
        self._subs: dict[str, Any] = {}

        if node is not None:
            self._attach_ros(node)

    def reset_time(self) -> None:
        """Clear observations registered in the previous ROS clock epoch."""
        with self._lock:
            self._cloud_epoch += 1
            self._registered_clouds.clear()
            self._color_images.clear()
            self._matched_lidar = None
            self._cal_colored_lidar = None
            self._front_rosette_ring.clear()
            self._rear_rosette_ring.clear()
            self._front_static_voxels.clear()
            self._rear_static_voxels.clear()
            self._front_static_frames = 0
            self._rear_static_frames = 0
            self._depth_ema_disp.clear()
            self._depth_ema_hits.clear()
            self._depth_ema_miss.clear()
            self._depth_ema_frames = 0
            self._depth_stable_grid = None
            self._stationary_anchor_pose = None
            self._semantics.reset_time()

    def _semantic_now(self):
        if getattr(self._node, "environment", None) == "simulation":
            return getattr(self._node, "sim_clock", None)
        return time.time()

    def _on_semantic(self, message):
        self._semantics.receive(message, self._semantic_now())

    def _attach_ros(self, node: Any) -> None:
        from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
        from std_msgs.msg import String

        semantic_sub = node.create_subscription(String, self._semantics.topic, self._on_semantic, qos_profile_sensor_data)
        self._semantics.topic = semantic_sub.topic_name

        node.create_subscription(String, "/edge/localization/status", self._on_loc_status, 10)
        node.create_subscription(String, "/edge/perception/lidar_quality", self._on_lidar_quality, 10)
        node.create_subscription(String, os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga"), self._on_rtk, 10)
        if self._use_cpp_viz and self._cpp_viz_topic:
            viz_qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST)
            self._subs["cpp_viz"] = node.create_subscription(String, self._cpp_viz_topic, self._on_cpp_viz, viz_qos)
        node.create_timer(1.0, self._discover_dynamic_topics)

    def _on_cpp_viz(self, msg: Any) -> None:
        try:
            payload = json.loads(msg.data)
        except (ValueError, TypeError):
            return
        if isinstance(payload, dict) and payload.get("schema_version") == 1:
            now = time.monotonic()
            if payload.get("transport") == "shm" and isinstance(payload.get("shm_path"), str):
                shm_path = payload["shm_path"]
                seq = int(payload.get("seq") or 0)
                with self._lock:
                    self._cpp_viz_shm_ref = (now, shm_path, seq)
                    if self._cpp_viz is not None:
                        self._cpp_viz = (now, self._cpp_viz[1])
                return
            with self._lock:
                self._cpp_viz_shm_ref = None
                self._cpp_viz = (now, payload)
                if isinstance(payload.get("front_topic"), str) and payload["front_topic"]:
                    self._front_lidar_topic = payload["front_topic"]
                if isinstance(payload.get("rear_topic"), str) and payload["rear_topic"]:
                    self._rear_lidar_topic = payload["rear_topic"]
                if isinstance(payload.get("rgb_topic"), str) and payload["rgb_topic"]:
                    self._rgb_topic = payload["rgb_topic"]
                if isinstance(payload.get("depth_topic"), str) and payload["depth_topic"]:
                    self._depth_topic = payload["depth_topic"]

    def latest_cpp_local_grid(self, now: float | None = None) -> tuple[float, dict[str, Any]] | None:
        """Return `(recv_mono, local_grid_dict)` from C++20 /dev/shm snapshot (SDD-080)."""
        if not self._use_cpp_viz:
            return None
        ts = time.monotonic() if now is None else now
        with self._lock:
            payload = self._resolve_cpp_viz_locked(ts)
            if not isinstance(payload, dict):
                return None
            lg = payload.get("local_grid")
            if not isinstance(lg, dict) or not lg.get("width") or not lg.get("height"):
                return None
            ref = self._cpp_viz_shm_ref
            recv_mono = ref[0] if ref is not None else (self._cpp_viz[0] if self._cpp_viz is not None else ts)
            return recv_mono, lg

    def _resolve_cpp_viz_locked(self, now: float) -> dict[str, Any] | None:
        ref = self._cpp_viz_shm_ref
        if ref is not None:
            ref_mono, shm_path, seq = ref
            if (now - ref_mono) > 3.5:
                return None
            if seq != self._cpp_viz_shm_seq or self._cpp_viz is None:
                norm = os.path.abspath(shm_path)
                allowed = norm.startswith("/dev/shm/") or os.environ.get("EDGE_ALLOW_LOCAL_VIZ_SHM") == "1"
                if allowed:
                    try:
                        with open(norm, "rb") as fh:
                            loaded = json.loads(fh.read().decode("utf-8"))
                        if isinstance(loaded, dict) and loaded.get("schema_version") == 1:
                            self._cpp_viz = (ref_mono, loaded)
                            self._cpp_viz_shm_seq = seq
                            if isinstance(loaded.get("front_topic"), str) and loaded["front_topic"]:
                                self._front_lidar_topic = loaded["front_topic"]
                            if isinstance(loaded.get("rear_topic"), str) and loaded["rear_topic"]:
                                self._rear_lidar_topic = loaded["rear_topic"]
                            if isinstance(loaded.get("rgb_topic"), str) and loaded["rgb_topic"]:
                                self._rgb_topic = loaded["rgb_topic"]
                            if isinstance(loaded.get("depth_topic"), str) and loaded["depth_topic"]:
                                self._depth_topic = loaded["depth_topic"]
                    except (OSError, ValueError):
                        pass
            return self._cpp_viz[1] if (self._cpp_viz is not None and (now - self._cpp_viz[0]) <= 3.5) else None
        return self._cpp_viz[1] if (self._cpp_viz is not None and (now - self._cpp_viz[0]) <= 3.5) else None

    def _discover_dynamic_topics(self) -> None:
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import BatteryState, CameraInfo, Image, PointCloud2

        topics = dict(self._node.get_topic_names_and_types())

        if self._use_cpp_viz:
            # SDD-078: Python console MUST NOT subscribe to high-frequency raw RGB/Depth/PointCloud2 streams.
            if "battery" not in self._subs:
                for cand in ("/lingao/battery_state", "/battery_state"):
                    if "sensor_msgs/msg/BatteryState" in topics.get(cand, []):
                        self._subs["battery"] = self._node.create_subscription(BatteryState, cand, self._on_battery, 10)
                        break
            return

        if "rgb" not in self._subs:
            for cand in (
                os.environ.get("EDGE_RGB_TOPIC", ""),
                "/camera/camera/color/image_raw",
                "/model/edge_rover/rgbd/image_raw",
                "/camera/color/image_raw",
            ):
                if cand and "sensor_msgs/msg/Image" in topics.get(cand, []):
                    self._rgb_topic = cand
                    self._subs["rgb"] = self._node.create_subscription(Image, cand, self._on_rgb, qos_profile_sensor_data)
                    break

        if "camera_info" not in self._subs:
            for cand in (
                os.environ.get("EDGE_CAMERA_INFO_TOPIC", ""),
                "/camera/camera/color/camera_info",
                "/model/edge_rover/rgbd/camera_info",
                "/camera/color/camera_info",
            ):
                if cand and "sensor_msgs/msg/CameraInfo" in topics.get(cand, []):
                    self._camera_info_topic = cand
                    self._subs["camera_info"] = self._node.create_subscription(
                        CameraInfo, cand, self._on_camera_info, qos_profile_sensor_data
                    )
                    break

        if "depth" not in self._subs:
            for cand in (
                os.environ.get("EDGE_DEPTH_TOPIC", ""),
                "/camera/camera/aligned_depth_to_color/image_raw",
                "/camera/camera/depth/image_rect_raw",
                "/model/edge_rover/rgbd/depth/image_raw",
                "/camera/depth/image_rect_raw",
            ):
                if cand and "sensor_msgs/msg/Image" in topics.get(cand, []):
                    self._depth_topic = cand
                    self._subs["depth"] = self._node.create_subscription(Image, cand, self._on_depth, qos_profile_sensor_data)
                    break

        configured = os.getenv("EDGE_RGBD_CLOUD_TOPIC")
        rgbd_topics = (configured,) if configured else ("/camera/camera/depth/color/points", "/edge/rgbd/points")
        for kind, candidates in (("rgbd_cloud", rgbd_topics),
                                 ("colored_lidar_cloud", (self._cloud_topics["colored_lidar_cloud"],))):
            if kind in self._subs:
                continue
            for topic in candidates:
                if not topic or "sensor_msgs/msg/PointCloud2" not in topics.get(topic, ()):
                    continue
                if self._rgbd_tf is None:
                    try:
                        from tf2_ros import Buffer, TransformListener
                        self._rgbd_tf = Buffer(node=self._node)
                        self._rgbd_listener = TransformListener(self._rgbd_tf, self._node)
                    except ImportError:
                        pass  # Clouds already in the body frame need no TF client.
                from rclpy.qos import QoSProfile, ReliabilityPolicy
                self._subs[kind] = self._node.create_subscription(
                    PointCloud2, topic, lambda msg, k=kind: self._on_registered_cloud(msg, k),
                    QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT))
                self._cloud_topics[kind] = self._subs[kind].topic_name
                break

        prefer_filtered = os.environ.get("EDGE_PREFER_RAW_LIDAR", "0") != "1"
        for key, raw_topic, filtered_topic, pitch, yaw in (
            ("front_lidar", self._front_lidar_topic, os.environ.get("EDGE_FRONT_FILTERED_TOPIC", "/livox/lidar_front/filtered"), 0.6977, 0.0),
            ("rear_lidar", self._rear_lidar_topic, os.environ.get("EDGE_REAR_FILTERED_TOPIC", "/livox/lidar_rear/filtered"), 0.0, math.pi),
        ):
            filtered_ready = prefer_filtered and bool(filtered_topic) and "sensor_msgs/msg/PointCloud2" in topics.get(filtered_topic, [])
            active_topic = filtered_topic if filtered_ready else raw_topic
            if key in self._subs:
                cur_topic = self._front_lidar_topic if key == "front_lidar" else self._rear_lidar_topic
                if not (filtered_ready and cur_topic != filtered_topic):
                    continue
                try:
                    self._node.destroy_subscription(self._subs.pop(key))
                except Exception:
                    self._subs.pop(key, None)
            if not active_topic:
                continue
            t_list = topics.get(active_topic, [])
            cloud_type = PointCloud2 if "sensor_msgs/msg/PointCloud2" in t_list else None
            if cloud_type is None and "livox_ros_driver2/msg/CustomMsg" in t_list:
                try:
                    from rosidl_runtime_py.utilities import get_message
                    cloud_type = get_message("livox_ros_driver2/msg/CustomMsg")
                except (ValueError, ImportError, AttributeError):
                    continue
            if cloud_type is not None:
                if key == "front_lidar":
                    self._front_lidar_topic = active_topic
                else:
                    self._rear_lidar_topic = active_topic
                from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
                sub_qos = qos_profile_sensor_data
                try:
                    pubs = self._node.get_publishers_info_by_topic(active_topic)
                    if any(getattr(getattr(p, "qos_profile", None), "reliability", None) == ReliabilityPolicy.RELIABLE for p in pubs):
                        sub_qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST)
                except Exception:
                    pass
                self._subs[key] = self._node.create_subscription(
                    cloud_type, active_topic, lambda msg, k=key, p=pitch, y=yaw: self._on_cloud(k, msg, p, y),
                    sub_qos,
                )

        if "battery" not in self._subs:
            for cand in ("/lingao/battery_state", "/battery_state"):
                if "sensor_msgs/msg/BatteryState" in topics.get(cand, []):
                    self._subs["battery"] = self._node.create_subscription(BatteryState, cand, self._on_battery, 10)
                    break

    def _rgbd_stamp_fresh(self, stamp_ns: int) -> bool:
        if getattr(self._node, "environment", None) == "simulation":
            now = self._node.sim_clock
            if now is None:
                return False
        else:
            now = time.time()
        return stamp_ns > 0 and -0.10 <= now - stamp_ns * 1e-9 <= RGBD_CLOUD_TTL_S

    def _rgbd_matrix(self, source_frame: str, stamp: Any) -> tuple | None:
        if source_frame == self._body_frame:
            return rotation((0, 0, 0), (0, 0, 0, 1))
        if self._rgbd_tf is None:
            return None
        from rclpy.time import Time
        from tf2_ros import TransformException
        try:
            tf = self._rgbd_tf.lookup_transform(self._body_frame, source_frame, Time.from_msg(stamp)).transform
            t, q = tf.translation, tf.rotation
            return rotation((t.x, t.y, t.z), (q.x, q.y, q.z, q.w))
        except (TransformException, ValueError):
            return None

    def _on_registered_cloud(self, msg: Any, kind: str) -> None:
        now = time.monotonic()
        stamp = msg.header.stamp
        stamp_ns = stamp.sec * 1_000_000_000 + stamp.nanosec
        frame = msg.header.frame_id
        with self._lock:
            epoch = self._cloud_epoch
            received, previous = self._registered_clouds.get(kind, (0.0, None))
            if previous and self._rgbd_stamp_fresh(int(previous["stamp_ns"])):
                if stamp_ns <= int(previous["stamp_ns"]) or now - received < 0.2:
                    return
        lidar_color = kind == "colored_lidar_cloud"
        result = None
        if frame and 0 <= stamp.nanosec < 1_000_000_000 and self._rgbd_stamp_fresh(stamp_ns):
            matrix = self._rgbd_matrix(frame, stamp)
            if matrix is not None:
                result = registered_cloud_preview(msg, matrix, lidar_color=lidar_color)
        if result is not None:
            result.update(source_id="lidar_camera_rgb" if lidar_color else "rgbd_registered",
                          topic=self._cloud_topics[kind], source_frame=frame,
                          frame=self._body_frame, stamp_ns=str(stamp_ns),
                          registration="same_frame" if frame == self._body_frame else "tf_at_sample")
            if lidar_color and self._color_image_topic:
                result["image_topic"] = self._color_image_topic
        with self._lock:
            if epoch == self._cloud_epoch and now >= self._registered_clouds.get(kind, (0.0, None))[0]:
                self._registered_clouds[kind] = (now, result)
                if lidar_color:
                    self._match_lidar_image()

    def _match_lidar_image(self):
        received, cloud = self._registered_clouds.get("colored_lidar_cloud", (0, None))
        if cloud and self._color_image_topic:
            for stamp, preview in reversed(self._color_images):
                if stamp == cloud["stamp_ns"]:
                    self._matched_lidar = (received, cloud, dict(preview, stamp_ns=stamp, topic=self._color_image_topic))
                    break

    def _fresh_cloud(self, kind, now):
        received, cloud = self._registered_clouds.get(kind, (0.0, None))
        if cloud and now - received <= RGBD_CLOUD_TTL_S and self._rgbd_stamp_fresh(int(cloud["stamp_ns"])):
            return cloud
        return None

    def refresh_active_calibration(self, *, force: bool = False) -> dict[str, Any] | None:
        """Hot-reload active_calibration.json whenever a calibration or recalibration publishes a new revision."""
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._active_cal_check_mono) < 0.50:
                return self._active_cal
            self._active_cal_check_mono = now
            path = self._active_cal_path
        if not path:
            with self._lock:
                self._active_cal = None
                self._active_cal_stat = None
                self._cal_colored_lidar = None
            return None
        try:
            st = os.stat(path)
            sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            with self._lock:
                self._active_cal = None
                self._active_cal_stat = None
                self._cal_colored_lidar = None
            return None
        with self._lock:
            if not force and sig == self._active_cal_stat:
                return self._active_cal
        loaded = load_active_calibration(path)
        with self._lock:
            changed = (loaded or {}).get("calibration_revision") != (self._active_cal or {}).get("calibration_revision")
            self._active_cal = loaded
            self._active_cal_stat = sig
            if changed or loaded is None:
                self._cal_colored_lidar = None
        if loaded is not None:
            self._recompute_calibrated_lidar_color(force=True)
        return loaded

    def _on_camera_info(self, msg: Any) -> None:
        raw_k = getattr(msg, "k", None)
        k = [float(v) for v in raw_k] if raw_k is not None else []
        if len(k) != 9:
            return
        raw_d = getattr(msg, "d", None)
        d = [float(v) for v in raw_d] if raw_d is not None else []
        norm = normalize_camera_intrinsics(
            k,
            width=int(getattr(msg, "width", 0) or 0) or None,
            height=int(getattr(msg, "height", 0) or 0) or None,
            distortion_model=str(getattr(msg, "distortion_model", "plumb_bob") or "plumb_bob"),
            d=d,
            frame=str(getattr(getattr(msg, "header", None), "frame_id", "") or "camera_color_optical_frame"),
            source="camera_info",
        )
        if norm is not None:
            with self._lock:
                self._camera_info = norm

    def _recompute_calibrated_lidar_color(self, *, force: bool = False) -> None:
        """Fuse live front Mid-360 points + D435 RGB using the hot-loaded verified calibration parameters."""
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._cal_fusion_mono) < 0.50:
                return
            active = self._active_cal
            if not active or not isinstance(active.get("extrinsics"), dict) or "front" not in active["extrinsics"]:
                self._cal_colored_lidar = None
                return
            if self._fresh_cloud("colored_lidar_cloud", now) is not None:
                return
            rgb_raw = self._rgb_raw
            front_raw = self._front_lidar_sensor
            depth_raw = self._depth_raw
            cam_info = self._camera_info
            rgb_topic = self._rgb_topic
            front_topic = self._front_lidar_topic
            body_frame = self._body_frame
            if not rgb_raw or not front_raw:
                return
            if (now - rgb_raw["mono"]) > 1.8 or (now - front_raw["mono"]) > 1.8:
                return
            if abs(rgb_raw["mono"] - front_raw["mono"]) > 0.65:
                return
            intrinsics = active.get("camera_intrinsics") or cam_info
            if not intrinsics:
                return
            front_ext = active["extrinsics"]["front"]
            self._cal_fusion_mono = now

        use_depth = depth_raw is not None and (now - depth_raw["mono"]) <= 1.8
        projected = project_calibrated_lidar_to_rgb(
            front_raw["points"],
            rgb_data=rgb_raw["data"],
            img_width=rgb_raw["width"],
            img_height=rgb_raw["height"],
            img_step=rgb_raw["step"],
            img_encoding=rgb_raw["encoding"],
            intrinsics=intrinsics,
            extrinsic_cam_from_lidar=front_ext,
            depth_data=depth_raw["data"] if use_depth else None,
            depth_width=depth_raw["width"] if use_depth else 0,
            depth_height=depth_raw["height"] if use_depth else 0,
            depth_step=depth_raw["step"] if use_depth else 0,
            depth_encoding=depth_raw["encoding"] if use_depth else "",
            lidar_id=0,
            max_points=2400,
        )
        if projected is None:
            return
        stamp_str = str(rgb_raw["stamp_ns"])
        projected.update(
            source_id="lidar_camera_rgb",
            topic=front_topic or "/livox/lidar_192_168_123_210",
            image_topic=rgb_topic or "/camera/camera/color/image_raw",
            source_frame=front_ext.get("child_frame", "front_mid360"),
            frame=body_frame,
            stamp_ns=stamp_str,
            registration="calibrated_extrinsic",
            calibration_revision=active["calibration_revision"],
            calibration_history_count=active.get("calibration_history_count", 1),
        )
        matched_img = None
        if isinstance(rgb_raw.get("preview"), dict):
            matched_img = dict(
                rgb_raw["preview"],
                stamp_ns=stamp_str,
                topic=rgb_topic or "/camera/camera/color/image_raw",
            )
        with self._lock:
            self._cal_colored_lidar = (now, projected, matched_img)

    def _on_rgb(self, msg: Any) -> None:
        now = time.monotonic()
        with self._lock:
            pairing = self._color_image_topic and self._rgb_topic == self._color_image_topic
            epoch = self._cloud_epoch
            if now - self._rgb_mono < (0.14 if pairing else 0.30):
                return
        preview = downsample_rgb_image(
            msg.data,
            width=int(msg.width),
            height=int(msg.height),
            step=int(msg.step),
            encoding=str(msg.encoding),
        )
        if preview is not None:
            stamp = getattr(getattr(msg, "header", None), "stamp", None)
            stamp_ns = (
                int(stamp.sec) * 1_000_000_000 + int(stamp.nanosec)
                if stamp is not None and (int(stamp.sec) > 0 or int(stamp.nanosec) > 0)
                else time.time_ns()
            )
            with self._lock:
                self._rgb = preview
                self._rgb_mono = now
                self._rgb_raw = {
                    "data": bytes(msg.data),
                    "width": int(msg.width),
                    "height": int(msg.height),
                    "step": int(msg.step),
                    "encoding": str(msg.encoding),
                    "stamp_ns": stamp_ns,
                    "mono": now,
                    "preview": preview,
                }
                if pairing and epoch == self._cloud_epoch:
                    if self._rgbd_stamp_fresh(stamp_ns):
                        self._color_images.append((str(stamp_ns), preview))
                        self._match_lidar_image()
            self._recompute_calibrated_lidar_color()

    def _stabilize_depth_grid(self, preview: dict[str, Any]) -> dict[str, Any]:
        """Disparity-domain (1/Z) temporal EMA + dropout hold for stationary D435 depth grids.

        Instantly overwrites on real depth jumps (> max(90mm, 7%)) and clears on robot motion
        so dynamic obstacles never leave ghost trails while static surfaces stop jumping.
        """
        cells = preview.get("cells_mm") or []
        n = len(cells)
        if not n or not self._stationary_state:
            self._depth_ema_disp.clear()
            self._depth_ema_hits.clear()
            self._depth_ema_miss.clear()
            self._depth_ema_frames = 0
            return preview
        if len(self._depth_ema_disp) != n:
            self._depth_ema_disp = [0.0] * n
            self._depth_ema_hits = [0] * n
            self._depth_ema_miss = [0] * n
            self._depth_ema_frames = 0
        self._depth_ema_frames += 1
        warmed = self._depth_ema_frames >= 4
        disp_buf = self._depth_ema_disp
        hits_buf = self._depth_ema_hits
        miss_buf = self._depth_ema_miss
        out_cells = [0] * n
        for i, mm in enumerate(cells):
            if mm > 0:
                d_new = 1000.0 / float(mm)
                prev_d = disp_buf[i]
                if prev_d > 0.0 and hits_buf[i] > 0:
                    prev_mm = 1000.0 / prev_d
                    if abs(mm - prev_mm) > max(90.0, 0.07 * prev_mm):
                        disp_buf[i] = d_new
                        hits_buf[i] = 1
                    else:
                        disp_buf[i] = prev_d + 0.25 * (d_new - prev_d)
                        if hits_buf[i] < 32:
                            hits_buf[i] += 1
                else:
                    disp_buf[i] = d_new
                    hits_buf[i] = 1
                miss_buf[i] = 0
                if not warmed or hits_buf[i] >= 2:
                    out_cells[i] = int(round(1000.0 / disp_buf[i]))
            else:
                if hits_buf[i] >= 3 and disp_buf[i] > 0.0 and miss_buf[i] < 2:
                    miss_buf[i] += 1
                    out_cells[i] = int(round(1000.0 / disp_buf[i]))
                else:
                    disp_buf[i] = 0.0
                    hits_buf[i] = 0
                    miss_buf[i] = 0
        return {**preview, "cells_mm": out_cells}

    def _on_depth(self, msg: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._depth_mono < 0.18:
                return
        preview = downsample_depth_image(
            msg.data,
            width=int(msg.width),
            height=int(msg.height),
            step=int(msg.step),
            encoding=str(msg.encoding),
        )
        if preview is not None:
            with self._lock:
                self._depth = preview
                self._depth_stable_grid = self._stabilize_depth_grid(preview)
                self._depth_mono = now
                self._depth_raw = {
                    "data": bytes(msg.data),
                    "width": int(msg.width),
                    "height": int(msg.height),
                    "step": int(msg.step),
                    "encoding": str(msg.encoding),
                    "mono": now,
                }

    @staticmethod
    def _merge_stationary_voxels(
        voxels: dict[tuple[int, int, int], list[float]],
        pts: list[list[float]],
        now: float,
        *,
        voxel_m: float = 0.04,
        ttl_s: float = 8.0,
        max_voxels: int = 16000,
        z_min: float = -0.12,
        z_max: float = 2.10,
    ) -> None:
        """Accumulate Mid-360 rosette hits into EMA-smoothed persistent 4 cm voxels (zero frame flicker)."""
        inv = 1.0 / voxel_m
        for pt in pts:
            bx, by, bz = float(pt[0]), float(pt[1]), float(pt[2])
            if not (z_min <= bz <= z_max) or (bx * bx + by * by) > 81.0:
                continue
            key = (int(math.floor(bx * inv)), int(math.floor(by * inv)), int(math.floor(bz * inv)))
            entry = voxels.get(key)
            if entry is not None:
                hits = entry[3] + 1.0
                alpha = 1.0 / min(12.0, hits)
                entry[0] += alpha * (bx - entry[0])
                entry[1] += alpha * (by - entry[1])
                entry[2] += alpha * (bz - entry[2])
                entry[3] = hits
                entry[4] = now
            elif len(voxels) < max_voxels:
                voxels[key] = [bx, by, bz, 1.0, now]
        if voxels:
            cutoff = now - ttl_s
            stale = [k for k, v in voxels.items() if v[4] < cutoff]
            for k in stale:
                del voxels[k]

    @staticmethod
    def _select_stable_voxels(
        voxels: dict[tuple[int, int, int], list[float]],
        frames: int,
        limit: int,
    ) -> list[list[float]]:
        """Deterministic workspace-first selection suppressing single-hit specks at all distances."""
        if not voxels or limit <= 0:
            return []
        min_hits = 2.0 if frames >= 5 else 1.0
        tier_corridor: list[tuple[int, float, float, float]] = []
        tier0: list[tuple[int, float, float, float]] = []
        tier1: list[tuple[int, float, float, float]] = []
        tier2: list[tuple[int, float, float, float]] = []
        for (kx, ky, kz), entry in voxels.items():
            bx, by, bz, hits = entry[0], entry[1], entry[2], entry[3]
            if hits < min_hits:
                continue
            r2 = bx * bx + by * by
            # Deterministic voxel hash keeps the exact same spatial sample stable frame-to-frame
            h = ((kx * 73856093) ^ (ky * 19349663) ^ (kz * 83492791)) & 0xFFFF
            if _in_forward_target_corridor(bx, by, bz):
                tier_corridor.append((h, bx, by, bz))
            elif r2 <= 23.04 and bz <= 1.85:  # <= 4.8 m workspace core
                tier0.append((h, bx, by, bz))
            elif bz <= 1.95:
                tier1.append((h, bx, by, bz))
            else:
                tier2.append((h, bx, by, bz))
        tier_corridor.sort(key=lambda item: item[0])
        if len(tier_corridor) >= limit:
            chosen = tier_corridor[:limit]
        else:
            tier0.sort(key=lambda item: item[0])
            chosen = tier_corridor + tier0[: limit - len(tier_corridor)]
            if len(chosen) < limit:
                tier1.sort(key=lambda item: item[0])
                chosen.extend(tier1[: limit - len(chosen)])
                if len(chosen) < limit:
                    tier2.sort(key=lambda item: item[0])
                    chosen.extend(tier2[: limit - len(chosen)])
        return [[round(x, 3), round(y, 3), round(z, 3)] for _, x, y, z in chosen]

    def _on_cloud(self, key: str, msg: Any, pitch: float, yaw: float) -> None:
        now = time.monotonic()
        with self._lock:
            if key == "front_lidar":
                if self._front_lidar is not None:
                    self._front_lidar_mono = now
                if now - self._front_parse_mono < 0.35:
                    return
                self._front_parse_mono = now
            else:
                if self._rear_lidar is not None:
                    self._rear_lidar_mono = now
                if now - self._rear_parse_mono < 0.35:
                    return
                self._rear_parse_mono = now
        mount = (0.215, 0.0, 0.200) if key == "front_lidar" else (-0.170, 0.110, 0.250)
        polar = summarize_pointcloud_polar(msg, pitch_rad=pitch, yaw_rad=yaw, mount_xyz=mount, max_3d_points=4200)
        with self._lock:
            pts_hi = list(polar.get("_pts_hi") or [])
            if key == "front_lidar":
                self._front_lidar = polar
                self._front_lidar_mono = now
                self._front_rosette_ring.append((now, pts_hi))
                sensor_pts = list(polar.get("_pts_sensor") or [])
                if self._stationary_state:
                    if self._front_static_frames < 10 or (now - self._front_voxel_mono) >= 1.0:
                        self._merge_stationary_voxels(self._front_static_voxels, pts_hi, now)
                        self._front_static_frames += 1
                        self._front_stable_cache = self._select_stable_voxels(
                            self._front_static_voxels, self._front_static_frames, 4200
                        )
                        self._merge_stationary_voxels(
                            self._front_sensor_voxels, sensor_pts, now,
                            voxel_m=0.04, ttl_s=8.0, max_voxels=12000, z_min=-3.5, z_max=3.5,
                        )
                        self._front_sensor_frames += 1
                        self._front_voxel_mono = now
                        stable_sensor = self._select_stable_voxels(
                            self._front_sensor_voxels, self._front_sensor_frames, 4800
                        )
                        if stable_sensor:
                            self._front_lidar_sensor = {"points": stable_sensor, "mono": now}
                    elif self._front_lidar_sensor is not None:
                        self._front_lidar_sensor["mono"] = now
                if not self._stationary_state or self._front_lidar_sensor is None:
                    self._front_lidar_sensor = {"points": sensor_pts, "mono": now}
            else:
                self._rear_lidar = polar
                self._rear_lidar_mono = now
                self._rear_rosette_ring.append((now, pts_hi))
                if self._stationary_state:
                    if self._rear_static_frames < 10 or (now - self._rear_voxel_mono) >= 1.0:
                        self._merge_stationary_voxels(self._rear_static_voxels, pts_hi, now)
                        self._rear_static_frames += 1
                        self._rear_stable_cache = self._select_stable_voxels(
                            self._rear_static_voxels, self._rear_static_frames, 2200
                        )
                        self._rear_voxel_mono = now
        if key == "front_lidar":
            self._recompute_calibrated_lidar_color()

    def _on_loc_status(self, msg: Any) -> None:
        try:
            payload = json.loads(msg.data)
        except ValueError:
            return
        if isinstance(payload, dict):
            with self._lock:
                self._loc_status = payload
                self._loc_mono = time.monotonic()

    def _on_lidar_quality(self, msg: Any) -> None:
        try:
            payload = json.loads(msg.data)
        except ValueError:
            return
        if isinstance(payload, dict):
            with self._lock:
                self._lidar_quality = payload
                self._lidar_quality_mono = time.monotonic()

    def _on_rtk(self, msg: Any) -> None:
        try:
            obs = parse_rtk_gngga_json(msg.data)
        except ValueError:
            return
        with self._lock:
            self._rtk = {
                "fix_quality": obs.fix_quality,
                "quality_label": obs.quality_label,
                "satellites": obs.satellites,
                "hdop": obs.hdop,
                "latitude": round(obs.latitude, 7),
                "longitude": round(obs.longitude, 7),
                "altitude": round(obs.altitude, 3),
                "admitted_tight": obs.admitted_tight,
            }
            self._rtk_mono = time.monotonic()

    def _on_battery(self, msg: Any) -> None:
        with self._lock:
            pct = float(msg.percentage) if math.isfinite(msg.percentage) else None
            if pct is not None and pct <= 1.0:
                pct = round(pct * 100.0, 1)
            self._battery = {
                "voltage_v": round(float(msg.voltage), 2) if math.isfinite(msg.voltage) else None,
                "percentage": pct,
                "current_a": round(float(msg.current), 2) if math.isfinite(msg.current) else None,
            }
            self._battery_mono = time.monotonic()

    def summary(self, snap: dict[str, Any]) -> dict[str, Any]:
        """Compact summary embedded into /api/state for instant robot digital-twin rendering."""
        now = time.monotonic()
        src = snap.get("sources") or {}
        scan = src.get("scan") or {}
        scan_data = (scan.get("data") or {}) if scan.get("fresh") else {}
        ranges = scan_data.get("ranges") or []
        rmin = scan_data.get("range_min") or 0.10
        rmax = scan_data.get("range_max") or 16.0
        amin = scan_data.get("angle_min", -math.pi)
        ainc = scan_data.get("angle_increment") or ((2.0 * math.pi) / max(1, len(ranges)))

        perimeter = {"front": None, "left": None, "right": None, "rear": None}
        buckets: dict[str, list[float]] = {"front": [], "left": [], "right": [], "rear": []}
        for i, v in enumerate(ranges):
            if v is None or not math.isfinite(v) or v < rmin or v >= rmax:
                continue
            ang = math.atan2(math.sin(amin + i * ainc), math.cos(amin + i * ainc))
            deg = math.degrees(ang)
            if -45.0 <= deg <= 45.0:
                buckets["front"].append(v)
            elif 45.0 < deg <= 135.0:
                buckets["left"].append(v)
            elif -135.0 <= deg < -45.0:
                buckets["right"].append(v)
            else:
                buckets["rear"].append(v)
        for k, vals in buckets.items():
            if vals:
                vals.sort()
                perimeter[k] = round(vals[max(0, int(len(vals) * 0.05))], 2)

        active_cal = self.refresh_active_calibration()
        with self._lock:
            loc = (self._loc_status or {}) if now - self._loc_mono <= 3.0 else {}
            if self._use_cpp_viz:
                cpp_payload = self._resolve_cpp_viz_locked(now)
                rgb_fresh = bool(cpp_payload and cpp_payload.get("rgb_fresh"))
                depth_fresh = bool(cpp_payload and cpp_payload.get("depth_fresh"))
                f_fresh = bool(cpp_payload and cpp_payload.get("front_fresh"))
                r_fresh = bool(cpp_payload and cpp_payload.get("rear_fresh"))
                rgbd_cloud = None
                cloud_fresh = False
                rgb_preview = cpp_payload.get("rgb_preview") if (cpp_payload and rgb_fresh) else None
                colored_lidar = cpp_payload.get("colored_lidar_cloud") if (cpp_payload and rgb_fresh and f_fresh) else None
                matched_image = rgb_preview if (colored_lidar and rgb_preview) else None
                rtk_fresh = self._rtk is not None and (now - self._rtk_mono) <= 5.0
                bat_fresh = self._battery is not None and (now - self._battery_mono) <= 10.0
                cal_lifecycle = evaluate_calibration_lifecycle(
                    active_cal,
                    recalibration_interval_days=self._recal_interval_days,
                    has_live_colored_cloud=bool(colored_lidar),
                    has_live_rgb=rgb_fresh,
                    has_live_front_lidar=f_fresh,
                )
                cal_state = cal_lifecycle["state"] if active_cal is not None else str(loc.get("calibration_state") or "uncalibrated_nominal")
                perc_src = (src.get("perception") or {})
                perc_data = (perc_src.get("data") or {}) if perc_src.get("fresh") else {}
                lq = (self._lidar_quality or {}) if now - self._lidar_quality_mono <= 3.0 else {}
                active_sources = list(loc.get("active_scan_sources") or perc_data.get("active_scan_sources") or [])
                if not active_sources and (src.get("scan") or {}).get("fresh"):
                    active_sources.append("fused_scan")
                front_lq = (lq.get("streams") or {}).get("front") if isinstance(lq.get("streams"), dict) else None
                slam_map = {
                    "backend": str(loc.get("slam_backend") or "wheel_imu_local"),
                    "engine": str(perc_data.get("engine") or lq.get("engine") or loc.get("perception_engine") or "cpp_O3"),
                    "mode": str(loc.get("mode") or "UNALIGNED"),
                    "aligned": bool(loc.get("aligned")),
                    "fast_livo2_active": bool(loc.get("fast_livo2_active")),
                    "fast_livo2_cloud_fresh": bool(loc.get("fast_livo2_cloud_fresh")),
                    "fast_livo2_ready": bool(lq.get("fast_livo2_ready")),
                    "lidar_proc_ms": front_lq.get("proc_ms") if isinstance(front_lq, dict) else None,
                    "viz_proc_ms": cpp_payload.get("proc_ms") if cpp_payload else None,
                    "map_proc_us": perc_data.get("map_proc_us"),
                    "scan_proc_us": perc_data.get("scan_proc_us"),
                    "map_hz": (src.get("map") or {}).get("rate_hz"),
                    "scan_hz": (src.get("scan") or {}).get("rate_hz"),
                }
                return {
                    "embodiment": "lingao_orin_nx_wheeled",
                    "body_frame": (cpp_payload.get("body_frame") if cpp_payload else None) or self._body_frame,
                    "rgbd_cloud": rgbd_cloud,
                    "colored_lidar_cloud": colored_lidar,
                    "lidar_color_image": matched_image,
                    "rgb_preview": rgb_preview,
                    "calibration_state": cal_state,
                    "calibration": cal_lifecycle,
                    "slam_map": slam_map,
                    "active_scan_sources": active_sources,
                    "semantic_observations": self._semantics.registered(src, now, self._semantic_now()),
                    "perimeter_m": perimeter,
                    "d435_sectors_m": cpp_payload.get("d435_sectors_m") if (cpp_payload and depth_fresh) else None,
                    "cloud_3d": (cpp_payload.get("cloud_3d") or []) if cpp_payload else [],
                    "cloud_3d_b64": (cpp_payload.get("cloud_3d_b64") or "") if cpp_payload else "",
                    "local_avoidance": cpp_payload.get("local_avoidance") if cpp_payload else None,
                    "rtk": self._rtk if rtk_fresh else loc.get("rtk"),
                    "battery": self._battery if bat_fresh else None,
                    "hotspots": {
                        "d435": {"fresh": rgb_fresh or depth_fresh, "rgb_fresh": rgb_fresh,
                                 "depth_fresh": depth_fresh, "cloud_fresh": False,
                                 "rgb_topic": self._rgb_topic, "depth_topic": self._depth_topic,
                                 "cloud_topic": ""},
                        "front_mid360": {"fresh": f_fresh, "topic": self._front_lidar_topic},
                        "rear_mid360": {"fresh": r_fresh, "topic": self._rear_lidar_topic},
                        "rtk": {"fresh": rtk_fresh, "topic": os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga")},
                        "imu": {"fresh": bool((src.get("imu") or {}).get("fresh")), "topic": (src.get("imu") or {}).get("topic", "/imu")},
                        "chassis": {"fresh": bool((src.get("odom") or {}).get("fresh")), "topic": (src.get("odom") or {}).get("topic", "/odom")},
                    },
                }

            rgb_fresh = self._rgb is not None and (now - self._rgb_mono) <= 3.0
            depth_fresh = self._depth is not None and (now - self._depth_mono) <= 3.0
            rgbd_cloud = self._fresh_cloud("rgbd_cloud", now)
            colored_lidar = self._fresh_cloud("colored_lidar_cloud", now)
            matched_image = None
            if colored_lidar and self._matched_lidar:
                received, paired, preview = self._matched_lidar
                # ROS callbacks may arrive in either order. Display a complete pair for at
                # most one second while waiting for the next frame's corresponding image.
                if now - received <= 1.0 and self._rgbd_stamp_fresh(int(paired["stamp_ns"])):
                    colored_lidar, matched_image = paired, preview
            elif colored_lidar is None and active_cal is not None and self._cal_colored_lidar is not None:
                c_mono, c_cloud, c_img = self._cal_colored_lidar
                if (now - c_mono) <= RGBD_CLOUD_TTL_S:
                    colored_lidar, matched_image = c_cloud, c_img
            cloud_fresh = rgbd_cloud is not None
            f_fresh = self._front_lidar is not None and now - self._front_lidar_mono <= 4.0
            r_fresh = self._rear_lidar is not None and now - self._rear_lidar_mono <= 4.0
            rtk_fresh = self._rtk is not None and (now - self._rtk_mono) <= 5.0
            bat_fresh = self._battery is not None and (now - self._battery_mono) <= 10.0

            cal_lifecycle = evaluate_calibration_lifecycle(
                active_cal,
                recalibration_interval_days=self._recal_interval_days,
                has_live_colored_cloud=bool(colored_lidar),
                has_live_rgb=rgb_fresh,
                has_live_front_lidar=f_fresh,
            )
            if active_cal is not None:
                cal_state = cal_lifecycle["state"]
            else:
                cal_state = str(loc.get("calibration_state") or "uncalibrated_nominal")
            perc_src = (src.get("perception") or {})
            perc_data = (perc_src.get("data") or {}) if perc_src.get("fresh") else {}
            lq = (self._lidar_quality or {}) if now - self._lidar_quality_mono <= 3.0 else {}
            active_sources = list(loc.get("active_scan_sources") or perc_data.get("active_scan_sources") or [])
            if not active_sources and (src.get("scan") or {}).get("fresh"):
                active_sources.append("fused_scan")
            front_lq = (lq.get("streams") or {}).get("front") if isinstance(lq.get("streams"), dict) else None
            slam_map = {
                "backend": str(loc.get("slam_backend") or "wheel_imu_local"),
                "engine": str(perc_data.get("engine") or lq.get("engine") or loc.get("perception_engine") or "python"),
                "mode": str(loc.get("mode") or "UNALIGNED"),
                "aligned": bool(loc.get("aligned")),
                "fast_livo2_active": bool(loc.get("fast_livo2_active")),
                "fast_livo2_cloud_fresh": bool(loc.get("fast_livo2_cloud_fresh")),
                "fast_livo2_ready": bool(lq.get("fast_livo2_ready")),
                "lidar_proc_ms": front_lq.get("proc_ms") if isinstance(front_lq, dict) else None,
                "map_proc_us": perc_data.get("map_proc_us"),
                "scan_proc_us": perc_data.get("scan_proc_us"),
                "map_hz": (src.get("map") or {}).get("rate_hz"),
                "scan_hz": (src.get("scan") or {}).get("rate_hz"),
            }

            odom_data = ((src.get("odom") or {}).get("data") or {}) if (src.get("odom") or {}).get("fresh") else {}
            vel_stationary = abs(float(odom_data.get("v") or 0.0)) < 0.03 and abs(float(odom_data.get("w") or 0.0)) < 0.05
            ox = odom_data.get("x")
            oy = odom_data.get("y")
            oyaw = odom_data.get("yaw")
            pose_moved = False
            if vel_stationary and all(isinstance(v, (int, float)) and math.isfinite(v) for v in (ox, oy, oyaw)):
                cur_pose = (float(ox), float(oy), float(oyaw))
                if self._stationary_anchor_pose is None:
                    self._stationary_anchor_pose = cur_pose
                else:
                    ax, ay, ayaw = self._stationary_anchor_pose
                    dyaw = abs(math.atan2(math.sin(cur_pose[2] - ayaw), math.cos(cur_pose[2] - ayaw)))
                    if math.hypot(cur_pose[0] - ax, cur_pose[1] - ay) > 0.025 or dyaw > 0.025:
                        pose_moved = True
            stationary = vel_stationary and not pose_moved
            if not stationary:
                if self._front_static_voxels or self._rear_static_voxels or self._front_sensor_voxels or self._depth_ema_disp:
                    self._front_static_voxels.clear()
                    self._rear_static_voxels.clear()
                    self._front_sensor_voxels.clear()
                    self._front_static_frames = 0
                    self._rear_static_frames = 0
                    self._front_sensor_frames = 0
                    self._front_stable_cache = None
                    self._rear_stable_cache = None
                    self._depth_ema_disp.clear()
                    self._depth_ema_hits.clear()
                    self._depth_ema_miss.clear()
                    self._depth_ema_frames = 0
                    self._depth_stable_grid = None
                self._stationary_anchor_pose = None
            self._stationary_state = stationary

            def _rosette_points(
                static_voxels: dict[tuple[int, int, int], list[float]],
                static_frames: int,
                ring: deque[tuple[float, list[list[float]]]],
                latest_pts: list[list[float]],
                limit: int,
                cached: list[list[float]] | None = None,
            ) -> list[list[float]]:
                if stationary and static_voxels:
                    if cached:
                        return cached
                    selected = self._select_stable_voxels(static_voxels, static_frames, limit)
                    if selected:
                        return selected
                if not stationary or len(ring) <= 1:
                    return _coprime_select(latest_pts, limit)
                merged: list[tuple[float, float, float]] = []
                for ts_m, frame_pts in ring:
                    if now - ts_m <= 0.65:
                        for pt in frame_pts:
                            merged.append((pt[0], pt[1], pt[2]))
                if not merged:
                    return _coprime_select(latest_pts, limit)
                return stratified_downsample_3d(merged, max_points=limit, voxel_m=0.045)

            cloud_3d: list[list[float | int]] = []
            cloud_3d_hi: list[list[float | int]] = []
            if f_fresh and self._front_lidar:
                for pt in (self._front_lidar.get("points_3d") or [])[:220]:
                    cloud_3d.append([pt[0], pt[1], pt[2], 0])
                for pt in _rosette_points(
                    self._front_static_voxels,
                    self._front_static_frames,
                    self._front_rosette_ring,
                    self._front_lidar.get("_pts_hi") or [],
                    4200,
                    self._front_stable_cache,
                ):
                    cloud_3d_hi.append([pt[0], pt[1], pt[2], 0])
            if r_fresh and self._rear_lidar:
                for pt in (self._rear_lidar.get("points_3d") or [])[:140]:
                    cloud_3d.append([pt[0], pt[1], pt[2], 1])
                for pt in _rosette_points(
                    self._rear_static_voxels,
                    self._rear_static_frames,
                    self._rear_rosette_ring,
                    self._rear_lidar.get("_pts_hi") or [],
                    2200,
                    self._rear_stable_cache,
                ):
                    cloud_3d_hi.append([pt[0], pt[1], pt[2], 1])
            if depth_fresh and self._depth:
                depth_src = self._depth_stable_grid if (stationary and self._depth_stable_grid is not None) else self._depth
                dep_pts = backproject_depth_points_3d(depth_src, max_points=650)
                for pt in dep_pts[:120]:
                    cloud_3d.append([pt[0], pt[1], pt[2], 2])
                for pt in dep_pts:
                    cloud_3d_hi.append([pt[0], pt[1], pt[2], 2])

            return {
                "embodiment": "lingao_orin_nx_wheeled",
                "body_frame": self._body_frame,
                "rgbd_cloud": rgbd_cloud,
                "colored_lidar_cloud": colored_lidar,
                "lidar_color_image": matched_image,
                "calibration_state": cal_state,
                "calibration": cal_lifecycle,
                "slam_map": slam_map,
                "active_scan_sources": active_sources,
                "semantic_observations": self._semantics.registered(src, now, self._semantic_now()),
                "perimeter_m": perimeter,
                "d435_sectors_m": (self._depth or {}).get("sectors_m") if depth_fresh else None,
                "cloud_3d": cloud_3d,
                "cloud_3d_b64": encode_tagged_points_3d_i16_b64(cloud_3d_hi),
                "rtk": self._rtk if rtk_fresh else loc.get("rtk"),
                "battery": self._battery if bat_fresh else None,
                "hotspots": {
                    "d435": {"fresh": rgb_fresh or depth_fresh or cloud_fresh, "rgb_fresh": rgb_fresh,
                             "depth_fresh": depth_fresh, "cloud_fresh": cloud_fresh,
                             "rgb_topic": self._rgb_topic, "depth_topic": self._depth_topic,
                             "cloud_topic": self._cloud_topics["rgbd_cloud"]},
                    "front_mid360": {"fresh": f_fresh, "topic": self._front_lidar_topic},
                    "rear_mid360": {"fresh": r_fresh, "topic": self._rear_lidar_topic},
                    "rtk": {"fresh": rtk_fresh, "topic": os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga")},
                    "imu": {"fresh": bool((src.get("imu") or {}).get("fresh")), "topic": (src.get("imu") or {}).get("topic", "/imu")},
                    "chassis": {"fresh": bool((src.get("odom") or {}).get("fresh")), "topic": (src.get("odom") or {}).get("topic", "/odom")},
                },
            }

    def frame_for_sensor(self, sensor_id: str, snap: dict[str, Any]) -> dict[str, Any]:
        """Return detailed live frame payload for a specific sensor popover."""
        if sensor_id not in VALID_SENSORS:
            raise ValueError(f"unknown sensor: {sensor_id}")
        now = time.monotonic()
        src = snap.get("sources") or {}
        summary = self.summary(snap)
        with self._lock:
            if sensor_id == "scene3d":
                return {
                    "sensor": "scene3d",
                    "body_frame": summary["body_frame"],
                    "rgbd_cloud": summary["rgbd_cloud"],
                    "colored_lidar_cloud": summary["colored_lidar_cloud"],
                    "calibration_state": summary["calibration_state"],
                    "active_scan_sources": summary["active_scan_sources"],
                    "perimeter_m": summary["perimeter_m"],
                    "cloud_3d": summary["cloud_3d"],
                    "extrinsics_nominal": {
                        "d435": {"xyz_m": [0.225, 0.0, 0.165], "rpy_deg": [0.0, 0.0, 0.0], "fov_deg": [86.0, 57.0]},
                        "front_mid360": {"xyz_m": [0.215, 0.0, 0.200], "rpy_deg": [0.0, 40.0, 0.0]},
                        "rear_mid360": {"xyz_m": [-0.170, 0.110, 0.250], "rpy_deg": [0.0, 0.0, 180.0]},
                        "rtk_antenna": {"xyz_m": [-0.140, -0.090, 0.340], "rpy_deg": [0.0, 0.0, 0.0]},
                        "safety_inflation_m": 0.08,
                    },
                }
            if sensor_id == "d435":
                d435 = summary["hotspots"]["d435"]
                rgb_out = (summary.get("rgb_preview") if self._use_cpp_viz else self._rgb) if d435["rgb_fresh"] else None
                viz_age = round(now - self._cpp_viz[0], 2) if (self._use_cpp_viz and self._cpp_viz is not None) else None
                return {
                    "sensor": "d435",
                    "label": "Intel RealSense D435 · RGB-D 视觉深度",
                    **d435,
                    "rgb_topic": self._rgb_topic or "/camera/camera/color/image_raw",
                    "depth_topic": self._depth_topic or "/camera/camera/aligned_depth_to_color/image_raw",
                    "rgb_age_s": viz_age if self._use_cpp_viz else (round(now - self._rgb_mono, 2) if self._rgb else None),
                    "depth_age_s": viz_age if self._use_cpp_viz else (round(now - self._depth_mono, 2) if self._depth else None),
                    "rgb": rgb_out,
                    "depth": self._depth if (not self._use_cpp_viz and d435["depth_fresh"]) else None,
                    "calibration_state": summary["calibration_state"],
                }
            if sensor_id in ("front_mid360", "rear_mid360"):
                is_front = sensor_id == "front_mid360"
                cloud = self._front_lidar if is_front else self._rear_lidar
                peer_cloud = self._rear_lidar if is_front else self._front_lidar
                mono = self._front_lidar_mono if is_front else self._rear_lidar_mono
                topic = self._front_lidar_topic if is_front else self._rear_lidar_topic
                own_fresh = summary["hotspots"][sensor_id]["fresh"]
                if not summary["hotspots"]["rear_mid360" if is_front else "front_mid360"]["fresh"]:
                    peer_cloud = None
                public_polar = {k: v for k, v in cloud.items() if not k.startswith("_")} if cloud and own_fresh else None
                return {
                    "sensor": sensor_id,
                    "label": "DJI Livox Mid-360 · 前倾 +40° 主雷达" if is_front else "DJI Livox Mid-360 · 后向 180° 避障雷达",
                    "topic": topic,
                    "ip": "192.168.123.210" if is_front else "192.168.123.211",
                    "mount": {"xyz_m": [0.215, 0.0, 0.200], "pitch_deg": 40.0} if is_front else {"xyz_m": [-0.170, 0.110, 0.250], "yaw_deg": 180.0},
                    "age_s": round(now - mono, 2) if cloud else None,
                    "fresh": own_fresh,
                    "polar": public_polar,
                    "peer_points_3d": (peer_cloud or {}).get("points_3d") or [],
                    "peer_points_3d_b64": (peer_cloud or {}).get("points_3d_b64") or "",
                    "cloud_3d": summary["cloud_3d"],
                    "cloud_3d_b64": summary.get("cloud_3d_b64") or "",
                    "fused_scan": (src.get("scan") or {}).get("data") if (src.get("scan") or {}).get("fresh") else None,
                    "calibration_state": summary["calibration_state"],
                }
            if sensor_id == "rtk":
                loc = (self._loc_status or {}) if now - self._loc_mono <= 3.0 else {}
                fresh = summary["hotspots"]["rtk"]["fresh"]
                return {
                    "sensor": "rtk",
                    "label": "单天线 GPS-RTK · 双帧消漂基准",
                    "topic": os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga"),
                    "age_s": round(now - self._rtk_mono, 2) if self._rtk else None,
                    "fresh": fresh,
                    "rtk": self._rtk if fresh else None,
                    "alignment": {k: loc[k] for k in
                                  ("mode", "aligned", "drift_correction_m", "drift_yaw_deg") if k in loc},
                }
            if sensor_id == "imu":
                imu_src = src.get("imu") or {}
                return {
                    "sensor": "imu",
                    "label": "Jetson Orin NX · 惯导姿态与计算单元",
                    "topic": imu_src.get("topic", "/imu"),
                    "age_s": imu_src.get("age_s"),
                    "fresh": bool(imu_src.get("fresh")),
                    "rate_hz": imu_src.get("rate_hz") if imu_src.get("fresh") else None,
                    "imu": imu_src.get("data") if imu_src.get("fresh") else None,
                }
            odom_src = src.get("odom") or {}
            cmd_src = src.get("cmd") or {}
            return {
                "sensor": "chassis",
                "label": "LingAo 4WD 差速底盘",
                "topic": odom_src.get("topic", "/lingao/odom"),
                "age_s": odom_src.get("age_s"),
                "fresh": bool(odom_src.get("fresh")),
                "rate_hz": odom_src.get("rate_hz") if odom_src.get("fresh") else None,
                "odom": odom_src.get("data") if odom_src.get("fresh") else None,
                "cmd": cmd_src.get("data") if cmd_src.get("fresh") else None,
                "battery": summary["battery"],
                "battery_age_s": round(now - self._battery_mono, 2) if self._battery else None,
                "perimeter_m": summary["perimeter_m"],
            }
