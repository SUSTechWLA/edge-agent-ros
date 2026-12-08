"""C++20 /dev/shm visualization frame reader & pure-Python sensor preview helpers (SDD-071 / SDD-078 / SDD-094).

Extracted from ``console/server/cockpit_streams.py`` so ``CockpitStreamHub`` stays
focused on ROS subscription lifecycle while SHM transport, pure-Python BMP/depth/pointcloud
downsamplers, and live records fallback live in a cohesive, zero-rclpy module.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import math
import os
import struct
import time
from typing import Any

from edge_contracts.mid360_filter import LIVOX_NOISE_TAG_MASK, is_clean_livox_tag

try:
    import numpy as _np
except ImportError:  # pragma: no cover - pure-stdlib host environments
    _np = None

CPP_VIZ_DEFAULT_TTL_S = 3.5


def prefer_cpp_data_plane() -> bool:
    """Return True when C++20 high-frequency data plane is preferred over Python raw ROS streams."""
    return (
        os.environ.get("EDGE_USE_CPP_VIZ", "0") == "1"
        or os.environ.get("EDGE_CONSOLE_PREFER_CPP_DATA_PLANE", "1") != "0"
    )


class CppVizShmReader:
    """Sequence-deduplicated reader for C++20 ``viz_fusion`` ``/dev/shm`` & topic snapshots.

    Eliminates repeated file opens and JSON parses across high-frequency ``/api/state``
    polls when the C++ sequence number has not advanced, while strictly enforcing
    ``/dev/shm`` path containment and frame TTL expiry.
    """

    def __init__(self, *, ttl_s: float = CPP_VIZ_DEFAULT_TTL_S) -> None:
        self.ttl_s = max(0.25, float(ttl_s))
        self.payload_entry: tuple[float, dict[str, Any]] | None = None
        self.shm_ref: tuple[float, str, int] | None = None
        self.shm_seq: int = -1
        self._shm_reads: int = 0
        self._shm_cache_hits: int = 0

    def ingest_payload(
        self,
        payload: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, str]:
        """Ingest a decoded ``/edge/perception/viz_preview`` JSON payload.

        Returns a dict of discovered sensor topic names (if present in the payload).
        """
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            return {}
        ts = time.monotonic() if now is None else float(now)
        if payload.get("transport") == "shm" and isinstance(payload.get("shm_path"), str):
            shm_path = payload["shm_path"]
            seq = int(payload.get("seq") or 0)
            self.shm_ref = (ts, shm_path, seq)
            if self.payload_entry is not None:
                self.payload_entry = (ts, self.payload_entry[1])
            return {}
        self.shm_ref = None
        self.payload_entry = (ts, payload)
        return self._extract_topics(payload)

    @staticmethod
    def _extract_topics(payload: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        for key in ("front_topic", "rear_topic", "rgb_topic", "depth_topic"):
            val = payload.get(key)
            if isinstance(val, str) and val:
                out[key] = val
        return out

    def resolve(self, now: float | None = None) -> tuple[dict[str, Any] | None, dict[str, str]]:
        """Return ``(payload_or_none, discovered_topics)`` enforcing TTL & path policy."""
        ts = time.monotonic() if now is None else float(now)
        discovered: dict[str, str] = {}
        ref = self.shm_ref
        if ref is not None:
            ref_mono, shm_path, seq = ref
            if (ts - ref_mono) > self.ttl_s:
                return None, discovered
            if seq != self.shm_seq or self.payload_entry is None:
                norm = os.path.abspath(shm_path)
                allowed = norm.startswith("/dev/shm/") or os.environ.get("EDGE_ALLOW_LOCAL_VIZ_SHM") == "1"
                if allowed:
                    try:
                        with open(norm, "rb") as fh:
                            loaded = json.loads(fh.read().decode("utf-8"))
                        if isinstance(loaded, dict) and loaded.get("schema_version") == 1:
                            self.payload_entry = (ref_mono, loaded)
                            self.shm_seq = seq
                            self._shm_reads += 1
                            discovered = self._extract_topics(loaded)
                    except (OSError, ValueError):
                        pass
            else:
                self._shm_cache_hits += 1
            if self.payload_entry is not None and (ts - self.payload_entry[0]) <= self.ttl_s:
                return self.payload_entry[1], discovered
            return None, discovered
        if self.payload_entry is not None and (ts - self.payload_entry[0]) <= self.ttl_s:
            return self.payload_entry[1], discovered
        return None, discovered

    def is_fresh(self, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        if self.shm_ref is not None and (ts - self.shm_ref[0]) <= self.ttl_s:
            return True
        return self.payload_entry is not None and (ts - self.payload_entry[0]) <= self.ttl_s

    def latest_local_grid(self, now: float | None = None) -> tuple[float, dict[str, Any]] | None:
        ts = time.monotonic() if now is None else float(now)
        payload, _ = self.resolve(ts)
        if not isinstance(payload, dict):
            return None
        lg = payload.get("local_grid")
        if not isinstance(lg, dict) or not lg.get("width") or not lg.get("height"):
            return None
        ref = self.shm_ref
        recv_mono = ref[0] if ref is not None else (self.payload_entry[0] if self.payload_entry is not None else ts)
        return recv_mono, lg

    def stats(self) -> dict[str, int]:
        return {
            "shm_reads": self._shm_reads,
            "shm_cache_hits": self._shm_cache_hits,
            "shm_seq": self.shm_seq,
        }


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
        x1 = cp * px + sp * pz
        z1 = -sp * px + cp * pz
        bx = cy * x1 - sy * py + mx
        by = sy * x1 + cy * py + my
        bz = z1 + mz
        dist = math.hypot(bx - mx, by - my)
        if not (0.16 <= dist <= max_range_m):
            return
        if -0.25 <= bx <= 0.25 and -0.18 <= by <= 0.18 and bz <= 0.42:
            return
        if -0.15 <= bz <= 2.75:
            pts_3d_raw.append((bx, by, bz))
            if len(pts_sensor_raw) < 6000:
                pts_sensor_raw.append((px, py, pz))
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
