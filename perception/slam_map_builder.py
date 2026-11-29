"""SLAM-agnostic 3D colored point-cloud (.pcd/.ply) compiler -> ROAM semantic costmaps & RGB orthophotos."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import struct
import time
from typing import Iterable, Optional
import zlib

from edge_contracts.occupancy import Grid, save_map
from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES, validate_semantic_layers
from edge_contracts.semantic_scene import attach_sign_entities, compact_scene


def _unpack_pcl_rgb(value: float | int, is_float: bool) -> tuple[int, int, int]:
    if is_float:
        packed = struct.unpack("<I", struct.pack("<f", float(value)))[0]
    else:
        packed = int(value) & 0xFFFFFFFF
    r = (packed >> 16) & 0xFF
    g = (packed >> 8) & 0xFF
    b = packed & 0xFF
    return r, g, b


def load_colored_point_cloud(
    path: str | Path,
    *,
    source_sensor: str = "front_mid360",
    slam_eligible: bool = True,
) -> list[tuple[float, float, float, int, int, int]]:
    """Read ASCII or binary_little_endian .pcd / .ply colored points. Rejects obstacle-only sensors."""
    if not slam_eligible or "rear" in source_sensor.lower():
        raise ValueError("sensor_not_slam_eligible_for_global_map")
    p = Path(path)
    raw = p.read_bytes()
    suffix = p.suffix.lower()
    if suffix == ".pcd":
        return _parse_pcd(raw)
    if suffix == ".ply":
        return _parse_ply_ascii(raw)
    raise ValueError(f"unsupported_point_cloud_format:{suffix}")


def _parse_pcd(raw: bytes) -> list[tuple[float, float, float, int, int, int]]:
    header_end = 0
    fields: list[str] = []
    sizes: list[int] = []
    types: list[str] = []
    counts: list[int] = []
    points_expected = 0
    data_mode = "ascii"
    pos = 0
    while pos < len(raw):
        nl = raw.find(b"\n", pos)
        if nl < 0:
            nl = len(raw)
        line = raw[pos:nl].decode("ascii", errors="replace").strip()
        pos = nl + 1
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        key = parts[0].upper()
        if key == "FIELDS":
            fields = [f.lower() for f in parts[1:]]
        elif key == "SIZE":
            sizes = [int(v) for v in parts[1:]]
        elif key == "TYPE":
            types = [t.upper() for t in parts[1:]]
        elif key == "COUNT":
            counts = [int(v) for v in parts[1:]]
        elif key == "POINTS":
            points_expected = int(parts[1])
        elif key == "DATA":
            data_mode = parts[1].lower()
            header_end = pos
            break
    if not fields or "x" not in fields or "y" not in fields or "z" not in fields:
        raise ValueError("pcd_missing_xyz_fields")
    if not counts:
        counts = [1] * len(fields)
    ix, iy, iz = fields.index("x"), fields.index("y"), fields.index("z")
    irgb = fields.index("rgb") if "rgb" in fields else (fields.index("rgba") if "rgba" in fields else -1)
    out: list[tuple[float, float, float, int, int, int]] = []

    if data_mode == "ascii":
        body = raw[header_end:].decode("ascii", errors="replace").splitlines()
        for line in body:
            vals = line.strip().split()
            if len(vals) < len(fields):
                continue
            x, y, z = float(vals[ix]), float(vals[iy]), float(vals[iz])
            if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                continue
            if irgb >= 0:
                is_flt = types[irgb] == "F" if irgb < len(types) else ("." in vals[irgb] or "e" in vals[irgb].lower())
                r, g, b = _unpack_pcl_rgb(float(vals[irgb]) if is_flt else int(float(vals[irgb])), is_flt)
            else:
                r = g = b = 180
            out.append((x, y, z, r, g, b))
        return out

    if data_mode != "binary":
        raise ValueError(f"unsupported_pcd_data_mode:{data_mode}")
    fmt_map = {("F", 4): "f", ("F", 8): "d", ("U", 1): "B", ("U", 2): "H", ("U", 4): "I", ("I", 1): "b", ("I", 2): "h", ("I", 4): "i"}
    fmt_chars = ["<"]
    offsets: list[int] = []
    stride = 0
    for f_type, f_size, f_cnt in zip(types, sizes, counts):
        offsets.append(stride)
        ch = fmt_map.get((f_type, f_size))
        if ch is None:
            raise ValueError(f"unsupported_pcd_field:{f_type}{f_size}")
        fmt_chars.append(f"{f_cnt}{ch}" if f_cnt > 1 else ch)
        stride += f_size * f_cnt
    body = memoryview(raw)[header_end:]
    n_pts = min(points_expected, len(body) // max(1, stride))
    rgb_is_float = irgb >= 0 and types[irgb] == "F"
    for idx in range(n_pts):
        base = idx * stride
        x = struct.unpack_from("<f" if sizes[ix] == 4 else "<d", body, base + offsets[ix])[0]
        y = struct.unpack_from("<f" if sizes[iy] == 4 else "<d", body, base + offsets[iy])[0]
        z = struct.unpack_from("<f" if sizes[iz] == 4 else "<d", body, base + offsets[iz])[0]
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            continue
        if irgb >= 0:
            raw_c = struct.unpack_from("<f" if rgb_is_float else "<I", body, base + offsets[irgb])[0]
            r, g, b = _unpack_pcl_rgb(raw_c, rgb_is_float)
        else:
            r = g = b = 180
        out.append((x, y, z, r, g, b))
    return out


def _parse_ply_ascii(raw: bytes) -> list[tuple[float, float, float, int, int, int]]:
    lines = raw.decode("ascii", errors="replace").splitlines()
    props: list[str] = []
    start = 0
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("property "):
            props.append(s.split()[-1].lower())
        elif s == "end_header":
            start = i + 1
            break
    ix, iy, iz = props.index("x"), props.index("y"), props.index("z")
    ir = props.index("red") if "red" in props else -1
    ig = props.index("green") if "green" in props else -1
    ib = props.index("blue") if "blue" in props else -1
    out = []
    for line in lines[start:]:
        vals = line.split()
        if len(vals) < len(props):
            continue
        x, y, z = float(vals[ix]), float(vals[iy]), float(vals[iz])
        r = int(vals[ir]) if ir >= 0 else 180
        g = int(vals[ig]) if ig >= 0 else 180
        b = int(vals[ib]) if ib >= 0 else 180
        out.append((x, y, z, r, g, b))
    return out


def encode_rgb_png(width: int, height: int, rgb_bytes: bytes | bytearray) -> bytes:
    """Minimal standard-library RGB PNG writer for top-down SLAM orthophotos."""
    if len(rgb_bytes) != width * height * 3:
        raise ValueError("invalid_rgb_buffer_length")

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    scanlines = bytearray()
    row_stride = width * 3
    for y in range(height):
        scanlines.append(0)
        start = y * row_stride
        scanlines.extend(rgb_bytes[start : start + row_stride])
    compressed = zlib.compress(bytes(scanlines), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def build_semantic_map_from_point_cloud(
    points: Iterable[tuple[float, float, float, int, int, int]],
    *,
    bounds: tuple[float, float, float, float],
    resolution_m: float = 0.10,
    frame: str = "map",
    locomotion_profile: str = "lingao_wheeled",
    ceiling_cut_m: float = 1.75,
    obstacle_min_h_m: float = 0.18,
    detections_3d: Optional[list[dict]] = None,
    output_dir: Optional[str | Path] = None,
    metadata: Optional[dict] = None,
    slam_backend: str = "slam_pointcloud",
) -> dict:
    """Project colored 3D SLAM points into OccupancyGrid, 4-channel ROAM layers, and RGB orthophoto."""
    if locomotion_profile not in LOCOMOTION_PROFILES:
        raise ValueError("invalid_locomotion_profile")
    x0, y0, x1, y1 = (float(v) for v in bounds)
    width = max(4, round((x1 - x0) / resolution_m))
    height = max(4, round((y1 - y0) / resolution_m))
    if width * height > 262144:
        raise ValueError("tile_exceeds_grid_cell_budget")

    total = width * height
    z_bins: list[list[float]] = [[] for _ in range(total)]
    rgb_sum = [[0, 0, 0, 0] for _ in range(total)]

    for x, y, z, r, g, b in points:
        gx = math.floor((x - x0) / resolution_m)
        gy = math.floor((y - y0) / resolution_m)
        if not (0 <= gx < width and 0 <= gy < height):
            continue
        idx = gy * width + gx
        z_bins[idx].append(float(z))
        acc = rgb_sum[idx]
        acc[0] += int(r)
        acc[1] += int(g)
        acc[2] += int(b)
        acc[3] += 1

    ground_z: list[Optional[float]] = [None] * total
    cells = [-1] * total
    roughness = [0.0] * total

    for idx, zs in enumerate(z_bins):
        if not zs:
            continue
        zs.sort()
        n = len(zs)
        g_z = zs[max(0, int(0.15 * (n - 1)))]
        ground_z[idx] = g_z
        low_returns = [z for z in zs if (z - g_z) < ceiling_cut_m]
        max_rel_h = (max(low_returns) - g_z) if low_returns else 0.0
        ground_band = [z for z in low_returns if (z - g_z) <= obstacle_min_h_m]
        if len(ground_band) >= 2:
            mean_g = sum(ground_band) / len(ground_band)
            roughness[idx] = math.sqrt(sum((z - mean_g) ** 2 for z in ground_band) / len(ground_band))
        cells[idx] = 100 if max_rel_h >= obstacle_min_h_m else 0

    prof = LOCOMOTION_PROFILES[locomotion_profile]
    risk = [0.0] * total
    traversable = [1.0] * total
    preferred = [0.5] * total
    steppable = [1.0] * total
    vocab_seen: set[str] = set()

    for y in range(height):
        for x in range(width):
            idx = y * width + x
            val = cells[idx]
            if val > 49:
                risk[idx], traversable[idx], preferred[idx], steppable[idx] = 1.0, 0.0, 0.0, 0.0
                continue
            if val < 0 or ground_z[idx] is None:
                risk[idx], traversable[idx], preferred[idx], steppable[idx] = 0.32, 0.65, 0.35, 0.85
                continue
            gz = ground_z[idx]
            max_dz = 0.0
            for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if 0 <= nx < width and 0 <= ny < height:
                    ngz = ground_z[ny * width + nx]
                    if ngz is not None and cells[ny * width + nx] == 0:
                        max_dz = max(max_dz, abs(gz - ngz))
            sigma = roughness[idx]
            if max_dz > 0.16:
                cells[idx] = 100
                risk[idx], traversable[idx], preferred[idx], steppable[idx] = 1.0, 0.0, 0.0, 0.0
            elif max_dz > 0.055:
                risk[idx], traversable[idx], preferred[idx], steppable[idx] = 0.46, 0.72, 0.25, 0.45
                vocab_seen.add("curb_step")
            elif max_dz > 0.030 or sigma > 0.018:
                risk[idx], traversable[idx], preferred[idx], steppable[idx] = 0.20, 0.88, 0.62, 0.76
                vocab_seen.add("gravel_rough")
            else:
                risk[idx], traversable[idx], preferred[idx], steppable[idx] = 0.06, 0.98, 0.90, 1.00
                vocab_seen.add("smooth_paved")

    ortho_rgb = bytearray(width * height * 3)
    for y in range(height):
        img_row = height - 1 - y
        for x in range(width):
            idx = y * width + x
            rs, gs, bs, cnt = rgb_sum[idx]
            dst = (img_row * width + x) * 3
            if cnt > 0:
                ortho_rgb[dst] = min(255, rs // cnt)
                ortho_rgb[dst + 1] = min(255, gs // cnt)
                ortho_rgb[dst + 2] = min(255, bs // cnt)
            else:
                ortho_rgb[dst : dst + 3] = b"\x18\x20\x1c"
    ortho_png = encode_rgb_png(width, height, ortho_rgb)

    grid_dict = {
        "frame": frame,
        "origin": [round(x0, 5), round(y0, 5), 0.0],
        "width": width,
        "height": height,
        "resolution": resolution_m,
        "cells": cells,
    }
    Grid(grid_dict)

    stamp_ns = max(1, int((metadata or {}).get("stamp_ns") or time.time() * 1_000_000_000))
    digest = hashlib.sha256(ortho_png + bytes(str(cells), "ascii")).hexdigest()
    vocab_schema = {
        "smooth_paved": {"risk": 0.06, "traversable": 0.98, "preferred": 0.90, "steppable": 1.00},
        "gravel_rough": {"risk": 0.20, "traversable": 0.88, "preferred": 0.62, "steppable": 0.76},
        "curb_step": {"risk": 0.46, "traversable": 0.72, "preferred": 0.25, "steppable": 0.45},
    }
    active_vocab = {k: vocab_schema[k] for k in sorted(vocab_seen)} or {"smooth_paved": vocab_schema["smooth_paved"]}
    semantic_layers = {
        "stamp_ns": stamp_ns,
        "valid_until_ns": stamp_ns + 7_200_000_000_000,
        "source_ref": digest,
        "locomotion_profile": locomotion_profile,
        "min_steppable": prof["min_steppable"],
        "steppable_weight": prof["steppable_weight"],
        "vocabulary": active_vocab,
        "risk": risk,
        "traversable": traversable,
        "preferred": preferred,
        "steppable": steppable,
    }
    validate_semantic_layers(semantic_layers, total, now_ns=stamp_ns)

    map_ref = {"id": (metadata or {}).get("map_id", "slam-campus-map"), "revision": digest, "frame": frame, "digest": digest}
    scene_nodes = [
        {
            "id": "region.slam_scan",
            "label": "三维彩色点云扫描建图区",
            "kind": "region",
            "state": "confirmed",
            "position_m": [round((x0 + x1) * 0.5, 3), round((y0 + y1) * 0.5, 3)],
        }
    ]
    scene_edges: list[list[str]] = []
    for det in (detections_3d or [])[:10]:
        node = {
            "id": str(det["id"]),
            "label": str(det["label"]),
            "kind": det.get("kind", "place"),
            "state": det.get("state", "confirmed"),
            "position_m": [float(v) for v in det["position_m"][:3]],
        }
        scene_nodes.append(node)
        _, links = attach_sign_entities(node, [scene_nodes[0]], max_distance_m=20.0, relation="attached_to")
        scene_edges.extend(links)
    scene_doc = compact_scene(
        {
            "version": 1,
            "scope": "map_revision",
            "frame": frame,
            "source_ref": digest,
            "stamp_ns": str(stamp_ns),
            "map_ref": map_ref,
            "nodes": scene_nodes[:12],
            "edges": scene_edges[:16],
            "omitted": 0,
        }
    )

    saved_manifest = None
    if output_dir is not None:
        out_path = Path(output_dir)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "robot_id": "lingao.vehicle1",
            "calibration_id": "calibrated_3d_rig",
            "operation_id": "slam_map_build",
            "state": "SUCCEEDED",
            "reason": "slam_colored_pcd_import",
            "slam_backend": slam_backend,
            "stamp_ns": stamp_ns,
            **(metadata or {}),
        }
        saved_manifest = save_map(out_path, grid_dict, metadata=meta)
        (out_path / "orthophoto.png").write_bytes(ortho_png)

    return {
        "map_ref": map_ref,
        "slam_backend": slam_backend,
        "grid": grid_dict,
        "semantic_layers": semantic_layers,
        "scene": scene_doc,
        "orthophoto_png_bytes": ortho_png,
        "saved_manifest": saved_manifest,
    }


# Legacy alias kept for SDD-065 backwards compatibility
build_semantic_map_from_livo_points = build_semantic_map_from_point_cloud
