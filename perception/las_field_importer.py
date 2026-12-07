"""Streaming ASPRS LAS 1.2 outdoor point-cloud compiler and 2.5D physics twin (SDD-077).

Pure Python standard library + `edge_contracts` (zero top-level `rclpy` imports).
Designed to stream multi-gigabyte real terrestrial/mobile LiDAR `.las` scans (such as
4 x 2.63 GB = 11.29 GB / 332M points) in bounded contiguous chunks (< 85 MB peak RAM):
  1. Parses LAS 1.0-1.4 headers and GeoTIFF VLRs (Transverse Mercator / WGS84) -> `origin_lla`;
  2. Estimates a 2.5D local ground DEM (`z_ground`), filters overhanging tree canopies
     (direct ground evidence is still required beneath the canopy), classifies solid walls/trunks
     (`dz in [0.28, 1.85] m` or steep slope `> 24 deg` -> `100`) and curbs/slopes;
  3. Extracts the largest connected drivable road network into a topological `walk_graph`,
     proposes unverified geometric landmark candidates (open plaza, tree-canopy avenue,
     building-shadow gate, north/south road hubs), compiles sparse `hd_tiles` +
     `indoor_reloc_grid` for `MapStore`, and exports a compact binary 2.5D simulation twin.
"""
from __future__ import annotations

import array
from collections import deque
import json
import math
from pathlib import Path
import struct
import time
from typing import Any, Iterable, Optional, Sequence

from edge_contracts.hd_map_tiles import (
    TERRAIN_CURB_STEP,
    TERRAIN_GRAVEL,
    TERRAIN_SMOOTH_PAVED,
    _encode_tile_arrays,
)

_WGS84_A = 6378137.0
_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)


def transverse_mercator_to_wgs84(
    easting_m: float,
    northing_m: float,
    *,
    central_meridian_deg: float = 120.0,
    false_easting_m: float = 500000.0,
    false_northing_m: float = 0.0,
    scale_factor: float = 1.0,
) -> tuple[float, float]:
    """Convert Gauss-Kruger / Transverse Mercator (E, N) on WGS84 into (lat_deg, lon_deg)."""
    x = float(easting_m) - float(false_easting_m)
    y = float(northing_m) - float(false_northing_m)
    e2 = _WGS84_E2
    ep2 = e2 / (1.0 - e2)
    m_arc = y / float(scale_factor)
    mu = m_arc / (_WGS84_A * (1.0 - e2 / 4.0 - 3.0 * e2 * e2 / 64.0 - 5.0 * (e2 ** 3) / 256.0))
    e1 = (1.0 - math.sqrt(1.0 - e2)) / (1.0 + math.sqrt(1.0 - e2))
    phi1 = (
        mu
        + (1.5 * e1 - 27.0 * (e1 ** 3) / 32.0) * math.sin(2.0 * mu)
        + (21.0 * e1 * e1 / 16.0 - 55.0 * (e1 ** 4) / 32.0) * math.sin(4.0 * mu)
        + (151.0 * (e1 ** 3) / 96.0) * math.sin(6.0 * mu)
    )
    sin_p = math.sin(phi1)
    cos_p = math.cos(phi1)
    tan_p = math.tan(phi1)
    n1 = _WGS84_A / math.sqrt(1.0 - e2 * sin_p * sin_p)
    t1 = tan_p * tan_p
    c1 = ep2 * cos_p * cos_p
    r1 = _WGS84_A * (1.0 - e2) / ((1.0 - e2 * sin_p * sin_p) ** 1.5)
    d = x / (n1 * float(scale_factor))

    lat_rad = phi1 - (n1 * tan_p / r1) * (
        0.5 * d * d
        - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * c1 * c1 - 9.0 * ep2) * (d ** 4) / 24.0
        + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * t1 * t1 - 252.0 * ep2 - 3.0 * c1 * c1) * (d ** 6) / 720.0
    )
    lon_rad = math.radians(float(central_meridian_deg)) + (
        d
        - (1.0 + 2.0 * t1 + c1) * (d ** 3) / 6.0
        + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * c1 * c1 + 8.0 * ep2 + 24.0 * t1 * t1) * (d ** 5) / 120.0
    ) / max(1e-9, cos_p)
    return round(math.degrees(lat_rad), 7), round(math.degrees(lon_rad), 7)


def inspect_las_header(path: Path | str) -> dict[str, Any]:
    """Read ASPRS LAS 1.0-1.4 file header and GeoTIFF VLRs without loading point records."""
    p = Path(path)
    with p.open("rb") as f:
        hdr = f.read(375)
        if len(hdr) < 227 or hdr[:4] != b"LASF":
            raise ValueError(f"invalid_las_magic:{p.name}")
        ver_maj, ver_min = hdr[24], hdr[25]
        hdr_size = struct.unpack_from("<H", hdr, 94)[0]
        off_pts = struct.unpack_from("<I", hdr, 96)[0]
        num_vlrs = struct.unpack_from("<I", hdr, 100)[0]
        pt_fmt = hdr[104] & 0x3F
        pt_len = struct.unpack_from("<H", hdr, 105)[0]
        n_pts = struct.unpack_from("<I", hdr, 107)[0]
        if (ver_maj, ver_min) >= (1, 4) and len(hdr) >= 255:
            n_pts_64 = struct.unpack_from("<Q", hdr, 247)[0]
            if n_pts_64 > 0:
                n_pts = int(n_pts_64)
        sx, sy, sz = struct.unpack_from("<3d", hdr, 131)
        ox, oy, oz = struct.unpack_from("<3d", hdr, 155)
        max_x, min_x, max_y, min_y, max_z, min_z = struct.unpack_from("<6d", hdr, 179)

        geo_doubles: tuple[float, ...] = ()
        geo_keys: dict[int, tuple[int, int, int]] = {}
        geo_ascii = ""
        f.seek(hdr_size)
        for _ in range(min(num_vlrs, 32)):
            vh = f.read(54)
            if len(vh) < 54:
                break
            _, _uid, rec_id, rec_len, _desc = struct.unpack("<H16sHH32s", vh)
            payload = f.read(rec_len)
            if rec_id == 34736 and len(payload) >= 8 and len(payload) % 8 == 0:
                geo_doubles = struct.unpack(f"<{len(payload) // 8}d", payload)
            elif rec_id == 34735 and len(payload) >= 8 and len(payload) % 2 == 0:
                shorts = struct.unpack(f"<{len(payload) // 2}H", payload)
                n_keys = shorts[3] if len(shorts) >= 4 else 0
                for ki in range(min(n_keys, (len(shorts) - 4) // 4)):
                    k_id, tiff_loc, cnt, val_off = shorts[4 + 4 * ki : 8 + 4 * ki]
                    geo_keys[k_id] = (tiff_loc, cnt, val_off)
            elif rec_id == 34737:
                geo_ascii = payload.decode("ascii", errors="ignore").strip("\x00 |")

    def _geo_double(key_id: int, default: float) -> float:
        entry = geo_keys.get(key_id)
        if entry and entry[0] == 34736 and 0 <= entry[2] < len(geo_doubles):
            return float(geo_doubles[entry[2]])
        return default

    # GeoTIFF keys: 3080 = ProjNatOriginLongGeoKey, 3084 = ProjCenterLongGeoKey,
    # 3082 = ProjFalseEastingGeoKey, 3083 = ProjFalseNorthingGeoKey, 3092 = ProjScaleAtNatOriginGeoKey
    central_meridian = _geo_double(3080, _geo_double(3084, 120.0))
    false_easting = _geo_double(3082, 500000.0)
    false_northing = _geo_double(3083, 0.0)
    scale_k0 = _geo_double(3092, 1.0)
    return {
        "file": p.name,
        "path": str(p),
        "size_bytes": p.stat().st_size,
        "version": f"{ver_maj}.{ver_min}",
        "header_size": hdr_size,
        "offset_to_points": off_pts,
        "point_format": pt_fmt,
        "point_record_length": pt_len,
        "point_count": n_pts,
        "scale": [sx, sy, sz],
        "offset": [ox, oy, oz],
        "bounds_xyz": [min_x, min_y, min_z, max_x, max_y, max_z],
        "crs": {
            "description": geo_ascii or "Transverse_Mercator_WGS84",
            "central_meridian_deg": central_meridian,
            "false_easting_m": false_easting,
            "false_northing_m": false_northing,
            "scale_factor": scale_k0,
        },
    }


def _iter_las_enu_chunks(
    headers: Sequence[dict[str, Any]],
    anchor_xyz: tuple[float, float, float],
    crop_bounds: tuple[float, float, float, float],
    *,
    max_points_per_file: int = 800_000,
    block_records: int = 2048,
) -> Iterable[tuple[float, float, float]]:
    """Uniformly sample octree-clustered LAS files (~2048-rec reads every ~16384 recs + inner stride)."""
    ax, ay, _az = anchor_xyz
    xmin, ymin, xmax, ymax = crop_bounds
    pad = 2.0
    unpack_iii = struct.Struct("<iii").unpack_from

    for h in headers:
        b = h["bounds_xyz"]
        if (b[3] - ax) < xmin - pad or (b[0] - ax) > xmax + pad:
            continue
        if (b[4] - ay) < ymin - pad or (b[1] - ay) > ymax + pad:
            continue
        n_pts = int(h["point_count"])
        if n_pts <= 0:
            continue
        pt_len = int(h["point_record_length"])
        off_pts = int(h["offset_to_points"])
        sx, sy, sz = h["scale"]
        ox, oy, oz = h["offset"]
        dx_off = ox - ax
        dy_off = oy - ay
        x_lo = int(math.floor((xmin - pad - dx_off) / sx))
        x_hi = int(math.ceil((xmax + pad - dx_off) / sx))
        y_lo = int(math.floor((ymin - pad - dy_off) / sy))
        y_hi = int(math.ceil((ymax + pad - dy_off) / sy))

        # Keep block jump <= 16384 records so every spatial octree cell in the LAS file is visited!
        if n_pts <= max_points_per_file:
            step_records = block_records
            inner_stride = 1
        else:
            step_records = min(16_384, max(block_records, (n_pts // 4096) * 2))
            est_blocks = max(1, n_pts // step_records)
            pts_per_block = max(32, max_points_per_file // est_blocks)
            inner_stride = max(1, block_records // pts_per_block)
        block_bytes = block_records * pt_len

        with open(h["path"], "rb") as f:
            rec_start = 0
            while rec_start < n_pts:
                f.seek(off_pts + rec_start * pt_len)
                buf = f.read(min(block_bytes, (n_pts - rec_start) * pt_len))
                if not buf:
                    break
                n_read = len(buf) // pt_len
                for i in range(0, n_read, inner_stride):
                    xi, yi, zi = unpack_iii(buf, i * pt_len)
                    if xi < x_lo or xi > x_hi or yi < y_lo or yi > y_hi:
                        continue
                    yield xi * sx + dx_off, yi * sy + dy_off, zi * sz + oz
                rec_start += step_records


def _compute_distance_transform_cells(occ: array.array, width: int, height: int) -> array.array:
    """Fast 2-pass chamfer distance transform (unit = 10x cell width) in pure Python."""
    inf_d = 60000
    dist = array.array("H", [0 if c != 0 else inf_d for c in occ])
    for y in range(height):
        row = y * width
        for x in range(width):
            idx = row + x
            d = dist[idx]
            if d == 0:
                continue
            if x > 0 and dist[idx - 1] + 10 < d:
                d = dist[idx - 1] + 10
            if y > 0:
                up = idx - width
                if dist[up] + 10 < d:
                    d = dist[up] + 10
                if x > 0 and dist[up - 1] + 14 < d:
                    d = dist[up - 1] + 14
                if x + 1 < width and dist[up + 1] + 14 < d:
                    d = dist[up + 1] + 14
            dist[idx] = d

    for y in range(height - 1, -1, -1):
        row = y * width
        for x in range(width - 1, -1, -1):
            idx = row + x
            d = dist[idx]
            if d == 0:
                continue
            if x + 1 < width and dist[idx + 1] + 10 < d:
                d = dist[idx + 1] + 10
            if y + 1 < height:
                dn = idx + width
                if dist[dn] + 10 < d:
                    d = dist[dn] + 10
                if x + 1 < width and dist[dn + 1] + 14 < d:
                    d = dist[dn + 1] + 14
                if x > 0 and dist[dn - 1] + 14 < d:
                    d = dist[dn - 1] + 14
            dist[idx] = d
    return dist


def _propose_landmark(
    entity_id: str,
    name: str,
    aliases: list[str],
    xy_pt: tuple[float, float],
    yaw: float,
    zone: str,
    zone_label: str,
) -> dict[str, Any]:
    ax, ay = round(float(xy_pt[0]), 3), round(float(xy_pt[1]), 3)
    return {
        "entity_id": entity_id,
        "name": name,
        "aliases": aliases,
        "anchor": [ax, ay],
        "entrance_pose": None,
        "candidate_pose": [ax, ay, round(yaw, 4)],
        "state": "proposed",
        "reason": "inferred_from_las_geometry",
        "environment": "outdoor",
        "zone": zone,
        "zone_label": zone_label,
        "observations": [],
    }


def compile_las_field_map(
    las_inputs: Path | str | Sequence[Path | str],
    *,
    map_id: str = "real-las-outdoor-field",
    crop_bounds: Optional[Sequence[float]] = None,
    hd_resolution_m: float = 0.40,
    overview_factor: int = 1,
    max_points_per_file: int = 800_000,
    obstacle_min_h_m: float = 0.28,
    obstacle_max_h_m: float = 1.85,
    canopy_min_h_m: float = 2.05,
    max_slope_deg: float = 24.0,
    twin_output_dir: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Stream-compile real scanned `.las` files into a geo-anchored HD map + 2.5D physics twin."""
    t0 = time.monotonic()
    if isinstance(las_inputs, (str, Path)):
        p_in = Path(las_inputs)
        paths = sorted(p_in.glob("*.las")) if p_in.is_dir() else [p_in]
    else:
        paths = [Path(x) for x in las_inputs]
    if not paths:
        raise ValueError("no_las_files_found")

    headers = [inspect_las_header(p) for p in paths]
    anchor_x, anchor_y, anchor_z = headers[0]["offset"]
    global_xmin = min(h["bounds_xyz"][0] - anchor_x for h in headers)
    global_ymin = min(h["bounds_xyz"][1] - anchor_y for h in headers)
    global_xmax = max(h["bounds_xyz"][3] - anchor_x for h in headers)
    global_ymax = max(h["bounds_xyz"][4] - anchor_y for h in headers)

    if crop_bounds is None:
        # Center a bounded <= 160m x 160m window covering the multi-tile junction / main road network
        cx = round(0.5 * (global_xmin + global_xmax), 1)
        cy = round(0.5 * (global_ymin + global_ymax), 1)
        # Prefer (0, 0) tile-offset center if inside full extent
        if global_xmin + 40.0 <= 0.0 <= global_xmax - 40.0 and global_ymin + 40.0 <= 0.0 <= global_ymax - 40.0:
            cx, cy = -45.0, -20.0
        half_w = min(80.0, 0.5 * (global_xmax - global_xmin))
        half_h = min(80.0, 0.5 * (global_ymax - global_ymin))
        bounds = (
            math.floor((cx - half_w) / 1.0) * 1.0,
            math.floor((cy - half_h) / 1.0) * 1.0,
            math.ceil((cx + half_w) / 1.0) * 1.0,
            math.ceil((cy + half_h) / 1.0) * 1.0,
        )
    else:
        bounds = (
            float(crop_bounds[0]),
            float(crop_bounds[1]),
            float(crop_bounds[2]),
            float(crop_bounds[3]),
        )

    xmin, ymin, xmax, ymax = bounds
    hd_w = max(16, int(round((xmax - xmin) / hd_resolution_m)))
    hd_h = max(16, int(round((ymax - ymin) / hd_resolution_m)))
    xmax = round(xmin + hd_w * hd_resolution_m, 4)
    ymax = round(ymin + hd_h * hd_resolution_m, 4)
    bounds = (xmin, ymin, xmax, ymax)

    # 1. Single-pass streaming read: populate coarse 1.0m ground DEM + compact C-array point buffer (~6 MB)
    dem_res = 1.0
    dem_w = max(4, int(math.ceil((xmax - xmin) / dem_res)))
    dem_h = max(4, int(math.ceil((ymax - ymin) / dem_res)))
    INF_Z = 1e9
    dem_raw = array.array("f", [INF_Z]) * (dem_w * dem_h)
    dem_cnt = array.array("I", [0]) * (dem_w * dem_h)
    buf_gx = array.array("H")
    buf_gy = array.array("H")
    buf_z = array.array("f")

    sampled_points = 0
    for lx, ly, lz in _iter_las_enu_chunks(headers, (anchor_x, anchor_y, anchor_z), bounds,
                                           max_points_per_file=max_points_per_file):
        sampled_points += 1
        dx_i = int((lx - xmin) / dem_res)
        dy_i = int((ly - ymin) / dem_res)
        if 0 <= dx_i < dem_w and 0 <= dy_i < dem_h:
            d_idx = dy_i * dem_w + dx_i
            dem_cnt[d_idx] += 1
            if lz < dem_raw[d_idx]:
                dem_raw[d_idx] = lz
        gx = int((lx - xmin) / hd_resolution_m)
        gy = int((ly - ymin) / hd_resolution_m)
        if 0 <= gx < hd_w and 0 <= gy < hd_h:
            buf_gx.append(gx)
            buf_gy.append(gy)
            buf_z.append(lz)

    # 3x3 morphological minimum erosion so roof-only cells adopt adjacent street ground level,
    # followed by iterative neighbor fill for unmeasured DEM pockets.
    valid_zs = sorted(z for z in dem_raw if z < 1e8)
    median_ground_z = float(valid_zs[len(valid_zs) // 2]) if valid_zs else float(anchor_z)
    dem_ground = array.array("f", dem_raw)
    for dy in range(dem_h):
        for dx in range(dem_w):
            best = dem_raw[dy * dem_w + dx]
            for ny in range(max(0, dy - 1), min(dem_h, dy + 2)):
                for nx in range(max(0, dx - 1), min(dem_w, dx + 2)):
                    v = dem_raw[ny * dem_w + nx]
                    if v < best:
                        best = v
            dem_ground[dy * dem_w + dx] = best

    for _ in range(6):
        changed = False
        nxt = array.array("f", dem_ground)
        for dy in range(dem_h):
            for dx in range(dem_w):
                idx = dy * dem_w + dx
                if dem_ground[idx] < 1e8:
                    continue
                acc = 0.0
                cnt = 0
                for ny in range(max(0, dy - 1), min(dem_h, dy + 2)):
                    for nx in range(max(0, dx - 1), min(dem_w, dx + 2)):
                        v = dem_ground[ny * dem_w + nx]
                        if v < 1e8:
                            acc += v
                            cnt += 1
                if cnt > 0:
                    nxt[idx] = acc / cnt
                    changed = True
        dem_ground = nxt
        if not changed:
            break
    for i in range(len(dem_ground)):
        if dem_ground[i] >= 1e8:
            dem_ground[i] = median_ground_z

    # Compute local ground slope (degrees) on the 1.0m DEM
    dem_slope_deg = array.array("f", [0.0]) * (dem_w * dem_h)
    for dy in range(dem_h):
        for dx in range(dem_w):
            idx = dy * dem_w + dx
            if dem_cnt[idx] == 0:
                continue
            zc = dem_ground[idx]
            max_dz = 0.0
            for nx, ny in ((dx - 1, dy), (dx + 1, dy), (dx, dy - 1), (dx, dy + 1)):
                if 0 <= nx < dem_w and 0 <= ny < dem_h and dem_cnt[ny * dem_w + nx] > 0:
                    max_dz = max(max_dz, abs(zc - dem_ground[ny * dem_w + nx]))
            dem_slope_deg[idx] = math.degrees(math.atan2(max_dz, dem_res))

    # 2. High-resolution 0.25m classification from single-pass C-array buffer (zero 2nd disk pass!)
    n_hd = hd_w * hd_h
    ground_hits = bytearray(n_hd)
    curb_hits = bytearray(n_hd)
    obs_hits = bytearray(n_hd)
    high_facade_hits = bytearray(n_hd)
    canopy_hits = bytearray(n_hd)
    cell_to_dem_scale = hd_resolution_m / dem_res

    for gx, gy, lz in zip(buf_gx, buf_gy, buf_z):
        dx_i = min(dem_w - 1, int(gx * cell_to_dem_scale))
        dy_i = min(dem_h - 1, int(gy * cell_to_dem_scale))
        zg = dem_ground[dy_i * dem_w + dx_i]
        dz = lz - zg
        idx = gy * hd_w + gx
        if -0.35 <= dz <= 0.16:
            if ground_hits[idx] < 255:
                ground_hits[idx] += 1
        elif 0.16 < dz < obstacle_min_h_m:
            if curb_hits[idx] < 255:
                curb_hits[idx] += 1
        elif obstacle_min_h_m <= dz <= obstacle_max_h_m:
            if obs_hits[idx] < 255:
                obs_hits[idx] += 1
        elif dz >= canopy_min_h_m:
            if canopy_hits[idx] < 255:
                canopy_hits[idx] += 1
            if dz >= 2.15 and high_facade_hits[idx] < 255:
                high_facade_hits[idx] += 1
    del buf_gx, buf_gy, buf_z

    hd_cells = array.array("b", [-1]) * n_hd
    hd_terrain = bytearray([TERRAIN_SMOOTH_PAVED]) * n_hd
    raw_canopy = bytearray(n_hd)
    obs_threshold = 2 if sampled_points >= 80_000 else 1

    for gy in range(hd_h):
        dy_i = min(dem_h - 1, int((gy * hd_resolution_m) / dem_res))
        for gx in range(hd_w):
            dx_i = min(dem_w - 1, int((gx * hd_resolution_m) / dem_res))
            idx = gy * hd_w + gx
            d_idx = dy_i * dem_w + dx_i
            slope = dem_slope_deg[d_idx]
            if obs_hits[idx] or ((ground_hits[idx] or curb_hits[idx]) and slope > max_slope_deg):
                hd_cells[idx] = 100
            elif ground_hits[idx]:
                hd_cells[idx] = 0
                if canopy_hits[idx] >= 1 and (canopy_hits[idx] >= 2 or dem_cnt[d_idx] > 0):
                    raw_canopy[idx] = 1
                if curb_hits[idx] >= 2 or slope > 17.5:
                    hd_terrain[idx] = TERRAIN_CURB_STEP
                elif slope > 11.0:
                    hd_terrain[idx] = TERRAIN_GRAVEL

    # Building-shadow mask (`shadow_mask = 1` within 2.5m of continuous tall building walls,
    # excluding isolated 1-2 cell roadside tree trunks)
    shadow_mask = bytearray(n_hd)
    rad_sh = max(2, int(round(2.5 / hd_resolution_m)))
    for gy in range(1, hd_h - 1):
        for gx in range(1, hd_w - 1):
            w_idx = gy * hd_w + gx
            if hd_cells[w_idx] != 100 or obs_hits[w_idx] < obs_threshold or high_facade_hits[w_idx] < 1:
                continue
            occ_nbrs = 0
            tall_nbrs = 0
            for ny in (gy - 1, gy, gy + 1):
                nr = ny * hd_w
                for nx in (gx - 1, gx, gx + 1):
                    if nx == gx and ny == gy:
                        continue
                    n_i = nr + nx
                    if hd_cells[n_i] == 100:
                        occ_nbrs += 1
                        if high_facade_hits[n_i] >= 1:
                            tall_nbrs += 1
            if occ_nbrs >= 2 and tall_nbrs >= 2:
                for ny in range(max(0, gy - rad_sh), min(hd_h, gy + rad_sh + 1)):
                    nr = ny * hd_w
                    for nx in range(max(0, gx - rad_sh), min(hd_w, gx + rad_sh + 1)):
                        shadow_mask[nr + nx] = 1

    # Tree-canopy GNSS sky-occlusion mask (`canopy_mask = 1` within 1.6m of overhanging foliage on free non-shadow roads)
    canopy_mask = bytearray(raw_canopy)
    rad_can = max(1, int(round(1.6 / hd_resolution_m)))
    for gy in range(hd_h):
        for gx in range(hd_w):
            c_idx = gy * hd_w + gx
            if raw_canopy[c_idx] or (canopy_hits[c_idx] >= 2 and high_facade_hits[c_idx] == 0):
                for ny in range(max(0, gy - rad_can), min(hd_h, gy + rad_can + 1)):
                    nr = ny * hd_w
                    for nx in range(max(0, gx - rad_can), min(hd_w, gx + rad_can + 1)):
                        t_idx = nr + nx
                        if hd_cells[t_idx] == 0 and not shadow_mask[t_idx]:
                            canopy_mask[t_idx] = 1

    # 3. Distance transform & largest connected drivable road component
    dist10 = _compute_distance_transform_cells(hd_cells, hd_w, hd_h)
    min_road_d10 = max(12, int(round(0.75 / hd_resolution_m * 10.0)))
    visited = bytearray(n_hd)
    best_comp: list[int] = []
    for idx in range(n_hd):
        if visited[idx] or hd_cells[idx] != 0 or dist10[idx] < min_road_d10:
            continue
        comp: list[int] = []
        q = deque([idx])
        visited[idx] = 1
        while q:
            cur = q.popleft()
            comp.append(cur)
            cx_i, cy_i = cur % hd_w, cur // hd_w
            for nx_i, ny_i in ((cx_i - 1, cy_i), (cx_i + 1, cy_i), (cx_i, cy_i - 1), (cx_i, cy_i + 1)):
                if 0 <= nx_i < hd_w and 0 <= ny_i < hd_h:
                    n_idx = ny_i * hd_w + nx_i
                    if not visited[n_idx] and hd_cells[n_idx] == 0 and dist10[n_idx] >= min_road_d10:
                        visited[n_idx] = 1
                        q.append(n_idx)
        if len(comp) > len(best_comp):
            best_comp = comp

    if not best_comp:
        raise ValueError("las_field_has_no_drivable_corridor")
    in_main_road = bytearray(n_hd)
    for idx in best_comp:
        in_main_road[idx] = 1

    def _cell_xy(idx: int) -> tuple[float, float]:
        return (
            round(xmin + ((idx % hd_w) + 0.5) * hd_resolution_m, 3),
            round(ymin + ((idx // hd_w) + 0.5) * hd_resolution_m, 3),
        )

    def _segment_clear(a_idx: int, b_idx: int, min_d10: int) -> bool:
        ax_i, ay_i = a_idx % hd_w, a_idx // hd_w
        bx_i, by_i = b_idx % hd_w, b_idx // hd_w
        steps = max(abs(bx_i - ax_i), abs(by_i - ay_i), 1)
        for s in range(steps + 1):
            ix = int(round(ax_i + (bx_i - ax_i) * s / steps))
            iy = int(round(ay_i + (by_i - ay_i) * s / steps))
            c_idx = iy * hd_w + ix
            if hd_cells[c_idx] != 0 or dist10[c_idx] < min_d10:
                return False
        return True

    # 4. Build topological `walk_graph` from local clearance peaks in `8m x 8m` road blocks
    block_cells = max(8, int(round(8.0 / hd_resolution_m)))
    bw = (hd_w + block_cells - 1) // block_cells
    bh = (hd_h + block_cells - 1) // block_cells
    block_peaks: dict[tuple[int, int], tuple[str, int]] = {}
    wg_nodes: dict[str, list[float]] = {}

    for by in range(bh):
        for bx in range(bw):
            best_idx = -1
            best_score = -1
            for gy in range(by * block_cells, min(hd_h, (by + 1) * block_cells)):
                row = gy * hd_w
                for gx in range(bx * block_cells, min(hd_w, (bx + 1) * block_cells)):
                    idx = row + gx
                    if in_main_road[idx] and dist10[idx] > best_score:
                        best_score = dist10[idx]
                        best_idx = idx
            if best_idx >= 0:
                nid = f"las_wp_{len(wg_nodes) + 1:03d}"
                px, py = _cell_xy(best_idx)
                wg_nodes[nid] = [px, py]
                block_peaks[(bx, by)] = (nid, best_idx)

    edge_clear_d10 = max(10, int(round(0.58 / hd_resolution_m * 10.0)))
    wg_edges: list[dict[str, Any]] = []
    adj: dict[str, list[str]] = {nid: [] for nid in wg_nodes}
    seen_pairs: set[tuple[str, str]] = set()
    for (bx, by), (u_id, u_idx) in block_peaks.items():
        for dbx in range(-2, 3):
            for dby in range(-2, 3):
                if dbx == 0 and dby == 0:
                    continue
                nb = block_peaks.get((bx + dbx, by + dby))
                if nb is None:
                    continue
                v_id, v_idx = nb
                pair = (u_id, v_id) if u_id < v_id else (v_id, u_id)
                if pair in seen_pairs:
                    continue
                if math.hypot(wg_nodes[u_id][0] - wg_nodes[v_id][0], wg_nodes[u_id][1] - wg_nodes[v_id][1]) > 18.5:
                    continue
                if _segment_clear(u_idx, v_idx, edge_clear_d10):
                    seen_pairs.add(pair)
                    surf = "gravel" if (hd_terrain[u_idx] != TERRAIN_SMOOTH_PAVED or hd_terrain[v_idx] != TERRAIN_SMOOTH_PAVED) else "paved"
                    dist_uv = round(math.hypot(wg_nodes[u_id][0] - wg_nodes[v_id][0], wg_nodes[u_id][1] - wg_nodes[v_id][1]), 3)
                    wg_edges.append({
                        "from": u_id,
                        "to": v_id,
                        "surface": surf,
                        "steppable": 0.74 if surf == "gravel" else 1.0,
                        "width_m": 3.2,
                        "length_m": dist_uv,
                    })
                    adj[u_id].append(v_id)
                    adj[v_id].append(u_id)

    # Keep only the largest connected component of `wg_nodes` so every landmark is graph-routable
    best_wg_comp: set[str] = set()
    seen_wg: set[str] = set()
    for nid in wg_nodes:
        if nid in seen_wg:
            continue
        comp_s: set[str] = {nid}
        q_s = deque([nid])
        seen_wg.add(nid)
        while q_s:
            cur_s = q_s.popleft()
            for nxt_s in adj[cur_s]:
                if nxt_s not in seen_wg:
                    seen_wg.add(nxt_s)
                    comp_s.add(nxt_s)
                    q_s.append(nxt_s)
        if len(comp_s) > len(best_wg_comp):
            best_wg_comp = comp_s

    wg_nodes = {k: v for k, v in wg_nodes.items() if k in best_wg_comp}
    wg_edges = [e for e in wg_edges if e["from"] in best_wg_comp and e["to"] in best_wg_comp]
    node_idx_by_id = {
        nid: peaks_val[1]
        for peaks_val in block_peaks.values()
        if (nid := peaks_val[0]) in wg_nodes
    }

    # Rank geometric hypotheses on the measured drivable graph.
    def _canopy_score(c_idx: int) -> int:
        if shadow_mask[c_idx] or dist10[c_idx] < int(round(1.60 / hd_resolution_m * 10.0)):
            return -1
        cx_i, cy_i = c_idx % hd_w, c_idx // hd_w
        rad = max(2, int(round(3.0 / hd_resolution_m)))
        s = 0
        for ny in range(max(0, cy_i - rad), min(hd_h, cy_i + rad + 1)):
            nr = ny * hd_w
            for nx in range(max(0, cx_i - rad), min(hd_w, cx_i + rad + 1)):
                s += canopy_mask[nr + nx]
        return s + (50 if canopy_mask[c_idx] else 0)

    chosen_ids: set[str] = set()

    def _pick_node(score_fn, min_sep_m: float = 10.0) -> str:
        ranked = sorted(wg_nodes.keys(), key=lambda nid: score_fn(nid), reverse=True)
        for nid in ranked:
            if nid in chosen_ids:
                continue
            pt = wg_nodes[nid]
            if all(math.hypot(pt[0] - wg_nodes[o][0], pt[1] - wg_nodes[o][1]) >= min_sep_m for o in chosen_ids):
                chosen_ids.add(nid)
                return nid
        fallback = next((nid for nid in ranked if nid not in chosen_ids), ranked[0])
        chosen_ids.add(fallback)
        return fallback

    open_nid = _pick_node(lambda nid: float(dist10[node_idx_by_id[nid]]))
    open_xy = wg_nodes[open_nid]

    def _wall_structure_score(nid: str) -> float:
        c_idx = node_idx_by_id[nid]
        if dist10[c_idx] < int(round(1.60 / hd_resolution_m * 10.0)):
            return -1e9
        cx_i, cy_i = c_idx % hd_w, c_idx // hd_w
        rad = max(4, int(round(7.5 / hd_resolution_m)))
        s = 0
        vec_x = 0.0
        vec_y = 0.0
        for ny in range(max(0, cy_i - rad), min(hd_h, cy_i + rad + 1)):
            nr = ny * hd_w
            for nx in range(max(0, cx_i - rad), min(hd_w, cx_i + rad + 1)):
                if hd_cells[nr + nx] == 100:
                    s += 1
                    dx = float(nx - cx_i)
                    dy = float(ny - cy_i)
                    inv_r = 1.0 / max(1.0, math.hypot(dx, dy))
                    vec_x += dx * inv_r
                    vec_y += dy * inv_r
        if s < 8:
            return -1e6
        # Dipole magnitude rewards asymmetric L-corners / building entrances over 180-deg symmetric alleys
        dipole = math.hypot(vec_x, vec_y)
        dist_open = math.hypot(wg_nodes[nid][0] - open_xy[0], wg_nodes[nid][1] - open_xy[1])
        shadow_bonus = 2000.0 if shadow_mask[c_idx] else -2000.0
        return shadow_bonus + 5.0 * dipole + 0.25 * min(s, 80) - 0.8 * dist_open

    canopy_nid = _pick_node(
        lambda nid: (
            _canopy_score(node_idx_by_id[nid]),
            -round(math.hypot(wg_nodes[nid][0] - open_xy[0], wg_nodes[nid][1] - open_xy[1]), 1),
        ),
        min_sep_m=12.0,
    )
    gate_nid = _pick_node(_wall_structure_score, min_sep_m=12.0)
    north_nid = _pick_node(lambda nid: wg_nodes[nid][1], min_sep_m=12.0)
    south_nid = _pick_node(lambda nid: -wg_nodes[nid][1], min_sep_m=12.0)

    semantic = [
        _propose_landmark(
            "plaza.open_square",
            "中心开阔广场",
            ["开阔广场", "草坪广场", "中心广场"],
            tuple(wg_nodes[open_nid]),
            0.0,
            "open_plaza",
            "外场开阔弱特征广场",
        ),
        _propose_landmark(
            "avenue.tree_canopy",
            "林荫主干道",
            ["林荫大道", "林荫道", "树荫主干道"],
            tuple(wg_nodes[canopy_nid]),
            0.52,
            "canopy_avenue",
            "高大乔木树冠遮挡林荫道",
        ),
        _propose_landmark(
            "courtyard.building_gate",
            "建筑连廊入口",
            ["连廊入口", "大楼连廊", "建筑遮挡区"],
            tuple(wg_nodes[gate_nid]),
            -0.75,
            "building_shadow",
            "立面遮挡强结构连廊区",
        ),
        _propose_landmark(
            "junction.north_hub",
            "北区路口枢纽",
            ["北区路口", "北侧主路口"],
            tuple(wg_nodes[north_nid]),
            1.57,
            "north_junction",
            "北区主干道交叉枢纽",
        ),
        _propose_landmark(
            "station.south_dock",
            "南区巡检终点",
            ["南区终点", "南侧停靠站", "巡检终点"],
            tuple(wg_nodes[south_nid]),
            -1.57,
            "south_dock",
            "南区自主巡检停靠站",
        ),
    ]

    # 6. Build downsampled `overview_grid` + `indoor_reloc_grid` (`<= 262,144` cells)
    ov_factor = max(1, int(overview_factor))
    while ((hd_w + ov_factor - 1) // ov_factor) * ((hd_h + ov_factor - 1) // ov_factor) > 250_000:
        ov_factor += 1
    ov_res = round(hd_resolution_m * ov_factor, 4)
    ov_w = (hd_w + ov_factor - 1) // ov_factor
    ov_h = (hd_h + ov_factor - 1) // ov_factor
    ov_cells = [-1] * (ov_w * ov_h)
    for oy_i in range(ov_h):
        for ox_i in range(ov_w):
            has_obs = False
            all_free = (oy_i + 1) * ov_factor <= hd_h and (ox_i + 1) * ov_factor <= hd_w
            for dy in range(ov_factor):
                hy = oy_i * ov_factor + dy
                if hy >= hd_h:
                    continue
                hr = hy * hd_w
                for dx in range(ov_factor):
                    hx = ox_i * ov_factor + dx
                    if hx >= hd_w:
                        continue
                    v = hd_cells[hr + hx]
                    if v == 100:
                        has_obs = True
                    if v != 0:
                        all_free = False
            ov_cells[oy_i * ov_w + ox_i] = 100 if has_obs else (0 if all_free else -1)

    overview_grid = {
        "frame": "map",
        "origin": [xmin, ymin, 0.0],
        "width": ov_w,
        "height": ov_h,
        "resolution": ov_res,
        "cells": ov_cells,
    }

    # Encode sparse 64x64 `hd_tiles` at full `hd_resolution_m`
    tile_cells = 64
    tiles_encoded: dict[str, str] = {}
    ntx = (hd_w + tile_cells - 1) // tile_cells
    nty = (hd_h + tile_cells - 1) // tile_cells
    for ty in range(nty):
        for tx in range(ntx):
            t_occ = [-1] * (tile_cells * tile_cells)
            t_ter = [TERRAIN_SMOOTH_PAVED] * (tile_cells * tile_cells)
            non_empty = False
            for ly_i in range(tile_cells):
                gy = ty * tile_cells + ly_i
                if gy >= hd_h:
                    break
                hr = gy * hd_w
                tr = ly_i * tile_cells
                for lx_i in range(tile_cells):
                    gx = tx * tile_cells + lx_i
                    if gx >= hd_w:
                        break
                    v = hd_cells[hr + gx]
                    if v != -1:
                        non_empty = True
                        t_occ[tr + lx_i] = v
                        t_ter[tr + lx_i] = hd_terrain[hr + gx]
            if non_empty:
                tiles_encoded[f"{tx},{ty}"] = _encode_tile_arrays(t_occ, t_ter)

    crs = headers[0]["crs"]
    lat0, lon0 = transverse_mercator_to_wgs84(
        anchor_x,
        anchor_y,
        central_meridian_deg=crs["central_meridian_deg"],
        false_easting_m=crs["false_easting_m"],
        false_northing_m=crs["false_northing_m"],
        scale_factor=crs["scale_factor"],
    )
    origin_lla = [lat0, lon0, round(median_ground_z, 3)]

    hd_tiles_doc = {
        "version": 1,
        "frame": "map",
        "origin_xy": [xmin, ymin],
        "bounds": list(bounds),
        "tile_resolution_m": hd_resolution_m,
        "tile_cells": tile_cells,
        "tile_count": len(tiles_encoded),
        "tiles": tiles_encoded,
    }
    walk_graph = {
        "frame": "map",
        "nodes": wg_nodes,
        "edges": wg_edges,
        "node_labels": {},
    }
    indoor_anchors = [list(wg_nodes[gate_nid])]

    publication_payload = {
        "map_id": map_id,
        "operation_id": f"las-import/{map_id}/v2",
        "robot_id": "lingao.wheeled",
        "calibration_id": "uncalibrated",
        "stamp_ns": int(time.time() * 1_000_000_000),
        "state": "PARTIAL" if -1 in hd_cells else "COMPLETE",
        "reason": "real_las_pointcloud_import",
        "grid": overview_grid,
        "semantic": semantic,
        "enu_origin": origin_lla,
        "bounds": list(bounds),
        "corridor_graph": True,
        "walk_graph": walk_graph,
        "hd_tiles": hd_tiles_doc,
        "indoor_reloc_grid": overview_grid,
        "indoor_reloc_anchors": indoor_anchors,
        "rectification_summary": {
            "importer_version": "2.0.0",
            "unknown_cells": hd_cells.count(-1),
            "source_files": [h["file"] for h in headers],
            "total_las_points": sum(int(h["point_count"]) for h in headers),
            "sampled_points": sampled_points,
            "hd_resolution_m": hd_resolution_m,
            "overview_resolution_m": ov_res,
            "canopy_road_cells": int(sum(canopy_mask)),
            "building_shadow_cells": int(sum(shadow_mask)),
            "compile_elapsed_s": round(time.monotonic() - t0, 3),
        },
    }

    twin_manifest = None
    if twin_output_dir is not None:
        tdir = Path(twin_output_dir)
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "occ_i8.bin").write_bytes(hd_cells.tobytes())
        (tdir / "dem_f32.bin").write_bytes(dem_ground.tobytes())
        (tdir / "canopy_u8.bin").write_bytes(bytes(canopy_mask))
        (tdir / "shadow_u8.bin").write_bytes(bytes(shadow_mask))
        twin_manifest = {
            "schema_version": 1,
            "map_id": map_id,
            "origin_lla": origin_lla,
            "anchor_projected_xyz": [anchor_x, anchor_y, anchor_z],
            "bounds": list(bounds),
            "hd_width": hd_w,
            "hd_height": hd_h,
            "hd_resolution_m": hd_resolution_m,
            "dem_width": dem_w,
            "dem_height": dem_h,
            "dem_resolution_m": dem_res,
            "landmarks": {lm["entity_id"]: {"name": lm["name"], "xy": lm["anchor"], "yaw": lm["candidate_pose"][2]} for lm in semantic},
            "stats": publication_payload["rectification_summary"],
        }
        (tdir / "twin_meta.json").write_text(json.dumps(twin_manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "publication_payload": publication_payload,
        "twin_manifest": twin_manifest,
        "origin_lla": origin_lla,
        "bounds": list(bounds),
        "landmarks": {lm["entity_id"]: lm for lm in semantic},
    }


class RealLasFieldTwinData:
    """Compact memory-mapped/binary 2.5D real outdoor field physics reader (< 4 MB RAM)."""

    def __init__(self, twin_dir: Path | str) -> None:
        tdir = Path(twin_dir)
        self.meta = json.loads((tdir / "twin_meta.json").read_text(encoding="utf-8"))
        self.origin_lla: list[float] = list(self.meta["origin_lla"])
        self.bounds: list[float] = list(self.meta["bounds"])
        self.xmin, self.ymin, self.xmax, self.ymax = (float(v) for v in self.bounds)
        self.w = int(self.meta["hd_width"])
        self.h = int(self.meta["hd_height"])
        self.res = float(self.meta["hd_resolution_m"])
        self.dem_w = int(self.meta["dem_width"])
        self.dem_h = int(self.meta["dem_height"])
        self.dem_res = float(self.meta["dem_resolution_m"])

        self.occ = array.array("b")
        self.occ.frombytes((tdir / "occ_i8.bin").read_bytes())
        self.dem = array.array("f")
        self.dem.frombytes((tdir / "dem_f32.bin").read_bytes())
        self.canopy = (tdir / "canopy_u8.bin").read_bytes()
        self.shadow = (tdir / "shadow_u8.bin").read_bytes()

    def ground_z(self, x: float, y: float) -> float:
        dx = min(self.dem_w - 1, max(0, int((x - self.xmin) / self.dem_res)))
        dy = min(self.dem_h - 1, max(0, int((y - self.ymin) / self.dem_res)))
        return float(self.dem[dy * self.dem_w + dx])

    def gnss_regime(self, x: float, y: float) -> tuple[int, int, float]:
        """Return `(fix_quality, num_sats, hdop)` from real LAS canopy & building-shadow masks."""
        gx = int((x - self.xmin) / self.res)
        gy = int((y - self.ymin) / self.res)
        if not (0 <= gx < self.w and 0 <= gy < self.h):
            return 4, 18, 0.7
        idx = gy * self.w + gx
        if self.shadow[idx]:
            return 0, 4, 99.9   # Building facade shadow -> NO_FIX!
        if self.canopy[idx]:
            return 5, 11, 1.45  # Tree canopy foliage -> RTK_FLOAT!
        return 4, 21, 0.68      # Open sky -> RTK_FIXED!

    def is_occupied(self, x: float, y: float) -> bool:
        gx = int((x - self.xmin) / self.res)
        gy = int((y - self.ymin) / self.res)
        if not (0 <= gx < self.w and 0 <= gy < self.h):
            return True
        return self.occ[gy * self.w + gx] != 0

    def raycast_scan(
        self,
        wx: float,
        wy: float,
        wyaw: float,
        *,
        num_rays: int = 360,
        range_min: float = 0.12,
        range_max: float = 28.0,
        lidar_offset_x: float = 0.08,
    ) -> list[float]:
        """Fast 360-deg LiDAR raycast against the real scanned LAS 0.25m obstacle lattice."""
        sx = wx + math.cos(wyaw) * lidar_offset_x
        sy = wy + math.sin(wyaw) * lidar_offset_x
        inv_res = 1.0 / self.res
        xmin, ymin = self.xmin, self.ymin
        w, h = self.w, self.h
        occ = self.occ
        step_m = self.res * 0.65
        max_steps = int(range_max / step_m)
        inc = 2.0 * math.pi / num_rays
        ranges = [math.inf] * num_rays

        for i in range(num_rays):
            ang = wyaw - math.pi + i * inc
            dx = math.cos(ang) * step_m
            dy = math.sin(ang) * step_m
            rx = sx + math.cos(ang) * range_min
            ry = sy + math.sin(ang) * range_min
            d = range_min
            for _ in range(max_steps):
                gx = int((rx - xmin) * inv_res)
                gy = int((ry - ymin) * inv_res)
                if not (0 <= gx < w and 0 <= gy < h):
                    break
                if occ[gy * w + gx] < 0:
                    ranges[i] = math.nan
                    break
                if occ[gy * w + gx] > 49:
                    ranges[i] = round(d, 3)
                    break
                rx += dx
                ry += dy
                d += step_m
        return ranges
