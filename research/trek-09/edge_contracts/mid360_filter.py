"""Pure-stdlib Livox MID-360 point-cloud quality filter & voxel outlier suppressor.

Enforces Livox SDK2 / MID-360 tag bit semantics so noisy flying pixels, ambient/dust
glare, secondary multipath returns, and near-chassis blind-zone reflections are stripped
while preserving exact per-point timestamp/offset_time, intensity, tag, and line fields
required by tight-coupled LIO/SLAM pipelines such as FAST-LIVO2.
"""
from __future__ import annotations

import math
import struct
from typing import Any, Iterable, Sequence

# Livox MID-360 tag byte bit-field contract (Livox SDK2 specification):
#   bits [1:0]: return sequence (00 = single/primary return; 01/10/11 = multi-return)
#   bits [3:2]: spatial noise confidence (00 = normal high confidence; non-zero = flying/edge noise)
#   bits [5:4]: intensity/ambient noise confidence (00 = normal; non-zero = dust/rain/glare)
#   bits [7:6]: reserved / return-mode flags
LIVOX_NOISE_TAG_MASK = 0x3F


def is_clean_livox_tag(tag: int, *, allow_multi_return: bool = False) -> bool:
    """Return True iff the Livox MID-360 point tag indicates a clean high-confidence return."""
    t = int(tag) & 0xFF
    if allow_multi_return:
        return (t & 0x3C) == 0
    return (t & LIVOX_NOISE_TAG_MASK) == 0


def point_in_box(
    x: float,
    y: float,
    z: float,
    box: tuple[float, float, float, float, float, float] | None,
) -> bool:
    """Return True if (x, y, z) falls inside (xmin, xmax, ymin, ymax, zmin, zmax)."""
    if box is None:
        return False
    xmin, xmax, ymin, ymax, zmin, zmax = box
    return xmin <= x <= xmax and ymin <= y <= ymax and zmin <= z <= zmax


def filter_mid360_records(
    records: Iterable[tuple[float, float, float, float, int, int, float]],
    *,
    min_range_m: float = 0.18,
    max_range_m: float = 40.0,
    self_box_sensor_m: tuple[float, float, float, float, float, float] | None = None,
    filter_tag: bool = True,
    allow_multi_return: bool = False,
    remove_isolated_outliers: bool = True,
    outlier_voxel_m: float = 0.12,
    outlier_min_neighbors: int = 2,
) -> tuple[list[tuple[float, float, float, float, int, int, float]], dict[str, int]]:
    """Filter raw MID-360 records (x, y, z, intensity, tag, line, timestamp) for FAST-LIVO2 & 3D display.

    Preserves exact original point coordinates and per-point timestamps/lines without modifying
    geometry or smearing temporal order (strictly single-frame safe for motion deskewing).
    """
    r2_min = min_range_m * min_range_m
    r2_max = max_range_m * max_range_m
    stats = {
        "raw": 0,
        "nonfinite_or_zero": 0,
        "tag_rejected": 0,
        "range_rejected": 0,
        "self_box_rejected": 0,
        "outlier_rejected": 0,
        "clean": 0,
    }
    stage1: list[tuple[float, float, float, float, int, int, float]] = []
    for rec in records:
        stats["raw"] += 1
        x, y, z, intensity, tag, line, stamp = rec
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            stats["nonfinite_or_zero"] += 1
            continue
        if x == 0.0 and y == 0.0 and z == 0.0:
            stats["nonfinite_or_zero"] += 1
            continue
        if filter_tag and not is_clean_livox_tag(tag, allow_multi_return=allow_multi_return):
            stats["tag_rejected"] += 1
            continue
        r2 = x * x + y * y + z * z
        if r2 < r2_min or r2 > r2_max:
            stats["range_rejected"] += 1
            continue
        if self_box_sensor_m is not None and point_in_box(x, y, z, self_box_sensor_m):
            stats["self_box_rejected"] += 1
            continue
        stage1.append((x, y, z, intensity, tag, line, stamp))

    if not remove_isolated_outliers or len(stage1) < 32 or outlier_voxel_m <= 0.0:
        stats["clean"] = len(stage1)
        return stage1, stats

    # Fast O(N) 3D hash-grid isolated flying-pixel suppressor:
    # A genuine physical surface point has at least `outlier_min_neighbors` returns inside its
    # 3x3x3 voxel neighborhood (~24 cm cube), whereas floating multipath/edge noise sits alone.
    inv_v = 1.0 / outlier_voxel_m
    voxel_counts: dict[tuple[int, int, int], int] = {}
    keys: list[tuple[int, int, int]] = []
    for rec in stage1:
        key = (int(math.floor(rec[0] * inv_v)), int(math.floor(rec[1] * inv_v)), int(math.floor(rec[2] * inv_v)))
        keys.append(key)
        voxel_counts[key] = voxel_counts.get(key, 0) + 1

    clean: list[tuple[float, float, float, float, int, int, float]] = []
    min_nb = max(1, int(outlier_min_neighbors))
    for rec, (vx, vy, vz) in zip(stage1, keys):
        c = voxel_counts[(vx, vy, vz)]
        if c >= min_nb:
            clean.append(rec)
            continue
        neighbors = c
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    if dx == 0 and dy == 0 and dz == 0:
                        continue
                    neighbors += voxel_counts.get((vx + dx, vy + dy, vz + dz), 0)
                    if neighbors >= min_nb:
                        break
                if neighbors >= min_nb:
                    break
            if neighbors >= min_nb:
                break
        if neighbors >= min_nb:
            clean.append(rec)
        else:
            stats["outlier_rejected"] += 1

    stats["clean"] = len(clean)
    return clean, stats


def unpack_livox_pointcloud2_records(
    data: bytes | memoryview,
    *,
    point_step: int,
    fields: Sequence[tuple[str, int, int]],
    is_bigendian: bool = False,
) -> list[tuple[float, float, float, float, int, int, float]]:
    """Unpack official livox_ros_driver2 PointCloud2 (x, y, z, [intensity], [tag], [line], [timestamp])."""
    if point_step < 12 or not data:
        return []
    fmap = {name: (int(offset), int(dtype)) for name, offset, dtype in fields}
    if not {"x", "y", "z"} <= set(fmap):
        return []
    endian = ">" if is_bigendian else "<"
    ox = fmap["x"][0]
    oy = fmap["y"][0]
    oz = fmap["z"][0]
    oi = fmap.get("intensity")
    ot = fmap.get("tag")
    ol = fmap.get("line")
    ots = fmap.get("timestamp") or fmap.get("offset_time")

    mv = memoryview(data)
    total = len(mv) // point_step
    out: list[tuple[float, float, float, float, int, int, float]] = []
    for idx in range(total):
        base = idx * point_step
        x = struct.unpack_from(endian + "f", mv, base + ox)[0]
        y = struct.unpack_from(endian + "f", mv, base + oy)[0]
        z = struct.unpack_from(endian + "f", mv, base + oz)[0]
        if oi is not None:
            o_off, o_dt = oi
            if o_dt == 7:
                intensity = float(struct.unpack_from(endian + "f", mv, base + o_off)[0])
            elif o_dt == 2:
                intensity = float(mv[base + o_off])
            else:
                intensity = 0.0
        else:
            intensity = 0.0
        tag = int(mv[base + ot[0]]) if (ot is not None and ot[1] in (1, 2)) else 0
        line = int(mv[base + ol[0]]) if (ol is not None and ol[1] in (1, 2)) else 0
        if ots is not None:
            t_off, t_dt = ots
            if t_dt == 8:
                stamp = float(struct.unpack_from(endian + "d", mv, base + t_off)[0])
            elif t_dt == 6:
                stamp = float(struct.unpack_from(endian + "I", mv, base + t_off)[0])
            elif t_dt == 7:
                stamp = float(struct.unpack_from(endian + "f", mv, base + t_off)[0])
            else:
                stamp = 0.0
        else:
            stamp = 0.0
        out.append((x, y, z, intensity, tag, line, stamp))
    return out


# Standard Livox PointXYZRTLT layout (26 bytes/pt, identical to official livox_ros_driver2 xfer_format=0)
LIVOX_POINT_STRUCT = struct.Struct("<ffffBBd")


def pack_livox_pointcloud2_records(
    records: Sequence[tuple[float, float, float, float, int, int, float]],
) -> bytes:
    """Pack cleaned records back into official 26-byte Livox PointXYZRTLT binary format."""
    buf = bytearray(len(records) * LIVOX_POINT_STRUCT.size)
    off = 0
    for x, y, z, intensity, tag, line, stamp in records:
        LIVOX_POINT_STRUCT.pack_into(
            buf,
            off,
            float(x),
            float(y),
            float(z),
            float(intensity),
            int(tag) & 0xFF,
            int(line) & 0xFF,
            float(stamp),
        )
        off += LIVOX_POINT_STRUCT.size
    return bytes(buf)
