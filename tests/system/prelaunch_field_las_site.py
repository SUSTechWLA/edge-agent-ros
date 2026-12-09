"""Live Real-Field Outdoor LAS Map + True-Color RGB Point Cloud + Production Agent/Survey/Console Acceptance Harness (SDD-091).

Runs the production Python services (zero-rclpy `agent/service.py`, `exploration/survey_providers.py`,
`exploration/survey_session.py`, `exploration/survey_service.py`, `sessions_plugin.projection`,
`console/server/history.py`, and production `console/web/*`) on the FULL real outdoor scanned LAS campus
compiled from `D:\\project\\外场模型\\0.las..3.las` (332,019,490 LiDAR points):
  - Full 56 m x 56 m active campus ROI (`[-30, 4]..[26, 60]`, 140x140 @ 0.4 m) with 4 real outdoor zones
    (`中心广场区`, `林荫主干道区`, `北区枢纽区`, `连廊建筑区`), real `walk_graph`, and 11 real facilities
    (`FH-01..03`, `CH-01..03`, `GATE-W`, `GATE-E`, `中心开阔广场`, `林荫主干道`, `北区路口枢纽`);
  - Live true-color 3D RGB LAS point cloud (`colored_lidar_cloud` + `rgbd_cloud`, ~3,440 RGB points/frame)
    streamed from `las_rgb_cloud.bin` directly into Console's `#map3d-canvas`;
  - Live perspective-projected D435 RGB camera frames rendered directly from the real LAS RGB point cloud;
  - Live WGS84 GPS-RTK telemetry (`6/6 有新帧`) derived from the LAS GeoTIFF projection (`29.933°N, 120.568°E`).
"""
from __future__ import annotations

import base64
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "console/server") not in sys.path:
    sys.path.insert(0, str(ROOT / "console/server"))

from edge_contracts.gnss_enu import enu_to_lla
from exploration.survey_providers import (
    Handler as ProvidersHTTP,
    SurveyProviderHTTP,
    build_provider_endpoints,
)
from exploration.survey_service import Handler as SurveyHTTP
from exploration.survey_session import Survey, register_inprocess_endpoints
from perception.las_field_importer import RealLasFieldTwinData
from sessions_plugin.projection import project as project_session, select_events
from tests.system.real_field_las_semantic_nl_sim import OUTDOOR_ZONES, WORLD_STATIC_FACILITIES
from collab_eval.service import resolve_console_collab_service
import history as console_history


START_POSE = (-15.6, 49.4, 0.0)  # Open central plaza facing east down tree-lined avenue
ROI_BOUNDS = (-30.0, 4.0, 26.0, 60.0)  # 56m x 56m -> 140x140 cells @ 0.4m real LAS resolution
TERMINAL = {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELED", "REJECTED"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def http_json(method: str, url: str, payload=None, timeout: float = 15.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
    except HTTPError as exc:
        raw = exc.read()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {"error": str(exc)}
        except Exception:
            body = {"error": raw.decode("utf-8", errors="replace")}
        return exc.code, body


def wait_http(url: str, timeout: float = 25.0):
    deadline = time.monotonic() + timeout
    last_err = None
    while time.monotonic() < deadline:
        try:
            code, body = http_json("GET", url, timeout=2.5)
            if 200 <= code < 500:
                return code, body
        except Exception as exc:
            last_err = exc
        time.sleep(0.15)
    raise RuntimeError(f"Service did not come up at {url}: {last_err}")


def extract_las_roi_grid(field: RealLasFieldTwinData, bounds=ROI_BOUNDS) -> dict:
    """Slice exact occupancy cells from the real compiled LAS 400x400 grid without inventing cells."""
    x0, y0, x1, y1 = bounds
    res = float(field.res)
    gx0 = max(0, int(math.floor((x0 - field.xmin) / res)))
    gy0 = max(0, int(math.floor((y0 - field.ymin) / res)))
    gx1 = min(field.w, int(math.ceil((x1 - field.xmin) / res)))
    gy1 = min(field.h, int(math.ceil((y1 - field.ymin) / res)))
    width = gx1 - gx0
    height = gy1 - gy0
    cells = []
    for gy in range(gy0, gy1):
        row_start = gy * field.w + gx0
        cells.extend(int(field.occ[row_start + dx]) for dx in range(width))
    origin_x = round(field.xmin + gx0 * res, 4)
    origin_y = round(field.ymin + gy0 * res, 4)
    return {
        "frame": "odom",
        "resolution": res,
        "origin": [origin_x, origin_y, 0.0],
        "width": width,
        "height": height,
        "cells": cells,
    }


def filter_walk_graph_roi(walk_graph: dict | None, bounds=ROI_BOUNDS) -> dict:
    """Clip real LAS walk_graph to the active campus ROI while preserving connectivity."""
    if not isinstance(walk_graph, dict):
        return {"nodes": [], "edges": []}
    x0, y0, x1, y1 = bounds
    raw_nodes = walk_graph.get("nodes") or []
    kept_nodes = []
    kept_ids = set()
    if isinstance(raw_nodes, dict):
        for nid, info in raw_nodes.items():
            xy = info.get("xy") if isinstance(info, dict) else info
            if isinstance(xy, (list, tuple)) and len(xy) >= 2 and x0 <= xy[0] <= x1 and y0 <= xy[1] <= y1:
                kept_ids.add(str(nid))
                kept_nodes.append({"id": str(nid), "x": float(xy[0]), "y": float(xy[1])})
    else:
        for row in raw_nodes:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            rx = row.get("x") if "x" in row else (row.get("xy")[0] if row.get("xy") else None)
            ry = row.get("y") if "y" in row else (row.get("xy")[1] if row.get("xy") else None)
            if rx is not None and ry is not None and x0 <= float(rx) <= x1 and y0 <= float(ry) <= y1:
                nid = str(row["id"])
                kept_ids.add(nid)
                kept_nodes.append({"id": nid, "x": float(rx), "y": float(ry), "xy": [float(rx), float(ry)]})
    kept_edges = []
    for e in walk_graph.get("edges") or []:
        if isinstance(e, dict):
            u, v = str(e.get("from") or ""), str(e.get("to") or "")
            if u in kept_ids and v in kept_ids:
                kept_edges.append(dict(e))
    return {"nodes": kept_nodes, "edges": kept_edges}


class LasRgbPointCloud:
    """Spatial-indexed true-color 3D RGB voxel cloud streamed from D:\\project\\外场模型\\0.las..1.las."""

    def __init__(self, cache_path: Path):
        self.cache_path = cache_path
        self.buckets: dict[tuple[int, int], list[tuple[float, float, float, int, int, int]]] = {}
        self.total_points = 0
        self.bucket_size = 2.0
        self._cam_cache_key: tuple[int, int, int] | None = None
        self._cam_cache_bmp: str = ""
        self._cloud_cache_key: tuple[int, int, int] | None = None
        self._cloud_cache_val: tuple[dict | None, dict | None, list] = (None, None, [])
        if cache_path.is_file():
            raw = cache_path.read_bytes()
            if len(raw) >= 24 and raw[:4] == b"LRGB":
                _, n_pts, _, _, _, _ = struct.unpack_from("<4sI4f", raw, 0)
                self.total_points = int(n_pts)
                bs = self.bucket_size
                b_map = self.buckets
                for x, y, dz, r, g, b in struct.iter_unpack("<fffBBB", raw[24:]):
                    k = (int(math.floor(x / bs)), int(math.floor(y / bs)))
                    lst = b_map.get(k)
                    if lst is None:
                        b_map[k] = [(x, y, dz, r, g, b)]
                    else:
                        lst.append((x, y, dz, r, g, b))

    def _gather_points(self, cx: float, cy: float, radius_m: float):
        bs = self.bucket_size
        bx0 = int(math.floor((cx - radius_m) / bs))
        bx1 = int(math.floor((cx + radius_m) / bs))
        by0 = int(math.floor((cy - radius_m) / bs))
        by1 = int(math.floor((cy + radius_m) / bs))
        b_map = self.buckets
        out = []
        for bx in range(bx0, bx1 + 1):
            for by in range(by0, by1 + 1):
                pts = b_map.get((bx, by))
                if pts:
                    out.extend(pts)
        return out

    def extract_cockpit_clouds(self, x: float, y: float, yaw: float, stamp_ns: int):
        """Return (colored_lidar_cloud, rgbd_cloud, fallback_cloud_3d) directly from real LAS RGB voxels."""
        qkey = (int(round(x * 5)), int(round(y * 5)), int(round(yaw * 10)))
        if qkey == self._cloud_cache_key:
            cl, rgbd, raw_c = self._cloud_cache_val
            if cl is not None:
                cl = {**cl, "stamp_ns": str(stamp_ns)}
            if rgbd is not None:
                rgbd = {**rgbd, "stamp_ns": str(stamp_ns)}
            return cl, rgbd, raw_c

        if not self.buckets:
            return None, None, []

        candidates = self._gather_points(x + 2.5 * math.cos(yaw), y + 2.5 * math.sin(yaw), 11.5)
        if not candidates:
            return None, None, []

        cy = math.cos(-yaw)
        sy = math.sin(-yaw)
        lidar_near = []
        lidar_far = []
        rgbd_pts = []
        stride = max(1, len(candidates) // 7500)
        for idx in range(0, len(candidates), stride):
            px, py, dz, r, g, b = candidates[idx]
            dx = px - x
            dy = py - y
            dist2 = dx * dx + dy * dy
            if dist2 > 165.0 or dist2 < 0.08:
                continue
            bx = cy * dx - sy * dy
            by = sy * dx + cy * dy
            bz = max(-0.20, min(5.5, dz))
            if abs(bx) > 28.0 or abs(by) > 28.0:
                continue
            row = (bx, by, bz, r, g, b, 0 if bx >= 0.0 else 1)
            if bx >= -2.0 and dist2 <= 95.0:
                lidar_near.append(row)
            else:
                lidar_far.append(row)
            if len(rgbd_pts) < 768 and 0.45 <= bx <= 13.0 and abs(by) <= bx * 0.82 and -0.15 <= bz <= 3.8:
                rgbd_pts.append((bx, by, bz, r, g, b))
        lidar_pts = (lidar_near[:2500] + lidar_far[:3072])[:3072]

        def _pack_cloud(rows, is_lidar: bool):
            n = len(rows)
            if n == 0:
                return None
            xyz_buf = bytearray(n * 6)
            rgb_buf = bytearray(n * 3)
            lid_buf = bytearray(n) if is_lidar else None
            pack_xyz = struct.Struct("<hhh").pack_into
            for i, row in enumerate(rows):
                bx, by, bz, r, g, b = row[:6]
                pack_xyz(
                    xyz_buf,
                    i * 6,
                    max(-32000, min(32000, int(round(bx * 1000.0)))),
                    max(-32000, min(32000, int(round(by * 1000.0)))),
                    max(-32000, min(32000, int(round(bz * 1000.0)))),
                )
                off = i * 3
                rgb_buf[off] = r
                rgb_buf[off + 1] = g
                rgb_buf[off + 2] = b
                if lid_buf is not None:
                    lid_buf[i] = row[6]
            doc = {
                "source_id": "lidar_camera_rgb" if is_lidar else "rgbd_registered",
                "source_frame": "livox_frame" if is_lidar else "camera_color_optical_frame",
                "frame": "base_link",
                "topic": "/livox/lidar_rgb_fused" if is_lidar else "/camera/depth/color/points",
                "image_topic": "/camera/color/image_raw",
                "registration": "calibrated_extrinsic",
                "stamp_ns": str(stamp_ns),
                "count": n,
                "xyz_mm_b64": base64.b64encode(xyz_buf).decode("ascii"),
                "rgb8_b64": base64.b64encode(rgb_buf).decode("ascii"),
            }
            if lid_buf is not None:
                doc["lidar_id_b64"] = base64.b64encode(lid_buf).decode("ascii")
            return doc

        cl = _pack_cloud(lidar_pts, True)
        rgbd = _pack_cloud(rgbd_pts, False)
        raw_c = [[round(p[0], 3), round(p[1], 3), round(p[2], 3), p[6]] for p in lidar_pts[::10]]
        self._cloud_cache_key = qkey
        self._cloud_cache_val = (cl, rgbd, raw_c)
        return cl, rgbd, raw_c

    def render_d435_camera_bmp(self, x: float, y: float, yaw: float, width: int = 192, height: int = 128) -> str:
        """Perspective-project real outdoor LAS RGB voxels into a live 24-bit D435 camera BMP."""
        qkey = (int(round(x * 4)), int(round(y * 4)), int(round(yaw * 8)))
        if qkey == self._cam_cache_key and self._cam_cache_bmp:
            return self._cam_cache_bmp

        row_pad = (4 - (width * 3) % 4) % 4
        row_size = width * 3 + row_pad
        pix = bytearray(row_size * height)
        zbuf = [999.0] * (width * height)

        # Natural outdoor daylight sky & asphalt ground backdrop (BMP rows are bottom-up)
        horizon_y = int(height * 0.46)
        for py in range(height):
            bmp_row = (height - 1 - py) * row_size
            if py < horizon_y:
                t = py / max(1, horizon_y)
                r0 = int(102 + 74 * t)
                g0 = int(152 + 56 * t)
                b0 = int(214 + 28 * t)
            else:
                t = (py - horizon_y) / max(1, height - horizon_y)
                r0 = int(92 - 22 * t)
                g0 = int(98 - 22 * t)
                b0 = int(102 - 20 * t)
            for px in range(width):
                off = bmp_row + px * 3
                pix[off] = b0
                pix[off + 1] = g0
                pix[off + 2] = r0

        # Project real LAS RGB points in front of the D435 camera (z_cam = 0.55m above ground)
        fx = width * 0.82
        fy = height * 1.05
        cx_px = width * 0.5
        cy_px = horizon_y + 4.0
        cam_z = 0.55
        c_yaw = math.cos(-yaw)
        s_yaw = math.sin(-yaw)

        candidates = self._gather_points(x + 9.0 * math.cos(yaw), y + 9.0 * math.sin(yaw), 16.0)
        stride = max(1, len(candidates) // 16000)
        for idx in range(0, len(candidates), stride):
            wx, wy, dz, r, g, b = candidates[idx]
            dx = wx - x
            dy = wy - y
            fwd = c_yaw * dx - s_yaw * dy
            if fwd < 0.65 or fwd > 26.0:
                continue
            left = s_yaw * dx + c_yaw * dy
            if abs(left) > fwd * 0.85:
                continue
            u = int(cx_px - (left / fwd) * fx)
            v = int(cy_px - ((dz - cam_z) / fwd) * fy)
            if u < 0 or u >= width or v < 0 or v >= height:
                continue
            splat = 2 if fwd < 6.0 else (1 if fwd < 14.0 else 0)
            for dv in range(-splat, splat + 1):
                vv = v + dv
                if vv < 0 or vv >= height:
                    continue
                z_row = vv * width
                bmp_row = (height - 1 - vv) * row_size
                for du in range(-splat, splat + 1):
                    uu = u + du
                    if uu < 0 or uu >= width:
                        continue
                    zi = z_row + uu
                    if fwd < zbuf[zi]:
                        zbuf[zi] = fwd
                        off = bmp_row + uu * 3
                        pix[off] = b
                        pix[off + 1] = g
                        pix[off + 2] = r

        file_size = 54 + len(pix)
        header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54) + struct.pack(
            "<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(pix), 2835, 2835, 0, 0
        )
        encoded = base64.b64encode(header + bytes(pix)).decode("ascii")
        self._cam_cache_key = qkey
        self._cam_cache_bmp = encoded
        return encoded


class LasPhysicsTwin:
    """20 Hz 2.5D LAS physics chassis + CoreHttpBridge ledger + Survey Rover interface."""

    def __init__(self, field: RealLasFieldTwinData, grid: dict, db_path: Path, start_pose=START_POSE):
        self.field = field
        self.grid = grid
        self.lock = threading.RLock()
        self.x, self.y, self.yaw = [float(v) for v in start_pose]
        self.v = 0.0
        self.w = 0.0
        self.contacts = 0
        self.pose_mode = "fresh"  # fresh | missing | wrong
        self.gnss_available = True
        self.active_mission_id: str | None = None
        self.active_waypoints: list[list[float]] = []
        self.wp_index = 0
        self.verified_points: list[list[float]] = []
        self.quiet_samples = 0
        self.quiet_start_mono = 0.0
        self.gateway_event_seq = 0
        self.missions: dict[str, dict] = {}
        self.motion_count = 0
        self.trajectory: list[dict] = []
        self.trail: deque = deque(maxlen=600)
        self.planned_path: list[list[float]] = []
        self.action_results: dict[str, dict] = {}
        self.motion_events: deque = deque(maxlen=64)
        self.observations: deque = deque(maxlen=96)
        self.observation_issue: str | None = None
        self.last_scan_ranges: list[float] = []
        self.last_scan_stamp = time.time()
        self.stop_event = threading.Event()
        self.event_listeners = []

        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS missions (mission_id TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT, verified_count INTEGER, points TEXT, created_at REAL)"
        )
        self.db.commit()

        self._record_trail()
        self._update_scan()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def close(self):
        self.stop_event.set()
        self._thread.join(timeout=2.0)
        self.db.close()

    def _emit_event(self, kind: str, detail: str, *, level: str = "info", operation_id=None, mission_id=None, data=None):
        for cb in list(self.event_listeners):
            try:
                cb(kind, detail, level=level, operation_id=operation_id, mission_id=mission_id, data=data or {})
            except Exception:
                pass

    def _save_mission(self, rec: dict):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO missions VALUES(?,?,?,?,?,?)",
                (
                    rec["mission_id"],
                    rec["state"],
                    rec["detail"],
                    rec["verified_count"],
                    json.dumps(rec["points"]),
                    rec["created_at"],
                ),
            )

    def _record_trail(self):
        now = time.time()
        pt = {"x": round(self.x, 4), "y": round(self.y, 4), "yaw": round(self.yaw, 4), "v": round(self.v, 4), "w": round(self.w, 4), "t": round(now, 3)}
        if not self.trail or math.hypot(self.x - self.trail[-1]["x"], self.y - self.trail[-1]["y"]) >= 0.08:
            self.trail.append({"x": pt["x"], "y": pt["y"], "stamp_s": now})
        if not self.trajectory or now - self.trajectory[-1]["t"] >= 0.15:
            self.trajectory.append(pt)

    def _update_scan(self):
        try:
            ranges = self.field.raycast_scan(self.x, self.y, self.yaw, num_rays=90, range_max=14.0)
            self.last_scan_ranges = [round(float(r), 3) if math.isfinite(r) else 14.0 for r in ranges]
        except Exception:
            self.last_scan_ranges = [8.0] * 90
        self.last_scan_stamp = time.time()

    def _loop(self):
        dt = 0.05
        max_v = 2.6
        max_w = 2.8
        scan_tick = 0
        while not self.stop_event.is_set():
            with self.lock:
                cmd_v = 0.0
                cmd_w = 0.0
                if self.active_mission_id is not None:
                    rec = self.missions[self.active_mission_id]
                    if rec["state"] == "CANCELING":
                        cmd_v = 0.0
                        cmd_w = 0.0
                        if abs(self.v) <= 0.015 and abs(self.w) <= 0.04:
                            if self.quiet_samples == 0:
                                self.quiet_start_mono = time.monotonic()
                            self.quiet_samples += 1
                            quiet_ms = (time.monotonic() - self.quiet_start_mono) * 1000.0
                            if self.quiet_samples >= 6 and quiet_ms >= 250.0:
                                rec["state"] = "CANCELED"
                                rec["detail"] = f"已按指令平顺刹停并核实 {self.quiet_samples} 帧静止"
                                self._save_mission(rec)
                                stamp_ns = time.time_ns()
                                self.gateway_event_seq += 1
                                gw_op = f"{rec['mission_id']}/waypoint/1"
                                res = {
                                    "event_id": f"gateway-lasboot1-{self.gateway_event_seq}",
                                    "kind": "action.result",
                                    "module": "edge.gateway",
                                    "code": "navigation.canceled",
                                    "operation_id": gw_op,
                                    "mission_id": rec["mission_id"],
                                    "outcome": "canceled",
                                    "stopped": True,
                                    "source": "edge.gateway",
                                    "stamp_ns": stamp_ns,
                                    "quiet_samples": self.quiet_samples,
                                    "gateway_operation_id": gw_op,
                                    "data": {
                                        "odom_stamp_ns": stamp_ns,
                                        "pose": [round(self.x, 4), round(self.y, 4), round(self.yaw, 4)],
                                        "stop_evidence": {
                                            "quiet_samples": self.quiet_samples,
                                            "accepted_samples": self.quiet_samples,
                                            "quiet_acquisition_ms": round(quiet_ms, 1),
                                            "quiet_arrival_ms": round(quiet_ms, 1),
                                            "last_linear_mps": round(abs(self.v), 4),
                                            "last_angular_rad_s": round(abs(self.w), 4),
                                            "authority_released": True,
                                        },
                                    },
                                }
                                self.action_results[gw_op] = res
                                self.action_results[rec["mission_id"]] = res
                                self.motion_events.append(res)
                                self._emit_event("action.result", rec["detail"], operation_id=gw_op, mission_id=rec["mission_id"], data=res)
                                self.active_mission_id = None
                                self.active_waypoints = []
                                self.planned_path = []
                        else:
                            self.quiet_samples = 0
                    elif rec["state"] == "RUNNING":
                        if self.wp_index < len(self.active_waypoints):
                            tx, ty = self.active_waypoints[self.wp_index]
                            dx, dy = tx - self.x, ty - self.y
                            dist = math.hypot(dx, dy)
                            is_final_wp = (self.wp_index == len(self.active_waypoints) - 1)
                            tol = 0.045 if is_final_wp else 0.28
                            if dist <= tol:
                                if not rec.get("continuous") or is_final_wp:
                                    self.verified_points.append([round(self.x, 4), round(self.y, 4)])
                                self.wp_index += 1
                                rec["verified_count"] = len(self.verified_points)
                                rec["points"] = list(self.verified_points)
                                self._save_mission(rec)
                                self.quiet_samples = 0
                            else:
                                desired_yaw = math.atan2(dy, dx)
                                err_yaw = math.remainder(desired_yaw - self.yaw, math.tau)
                                cmd_w = max(-max_w, min(max_w, 3.6 * err_yaw))
                                if abs(err_yaw) > 0.75:
                                    cmd_v = 0.08
                                else:
                                    approach = min(max_v, max(0.08, dist * (1.5 if is_final_wp else 2.2)))
                                    cmd_v = approach * max(0.30, math.cos(err_yaw))
                        else:
                            cmd_v = 0.0
                            cmd_w = 0.0
                            if abs(self.v) <= 0.015 and abs(self.w) <= 0.04:
                                if self.quiet_samples == 0:
                                    self.quiet_start_mono = time.monotonic()
                                self.quiet_samples += 1
                                quiet_ms = (time.monotonic() - self.quiet_start_mono) * 1000.0
                                if self.quiet_samples >= 6 and quiet_ms >= 250.0:
                                    rec["state"] = "SUCCEEDED"
                                    rec["detail"] = f"已到达目标并完成 {self.quiet_samples} 帧静止核验"
                                    rec["verified_count"] = len(self.verified_points)
                                    rec["points"] = list(self.verified_points)
                                    self._save_mission(rec)
                                    stamp_ns = time.time_ns()
                                    self.gateway_event_seq += 1
                                    gw_op = f"{rec['mission_id']}/waypoint/1"
                                    res = {
                                        "event_id": f"gateway-lasboot1-{self.gateway_event_seq}",
                                        "kind": "action.result",
                                        "module": "edge.gateway",
                                        "code": "navigation.arrived",
                                        "operation_id": gw_op,
                                        "mission_id": rec["mission_id"],
                                        "outcome": "arrived",
                                        "stopped": True,
                                        "source": "edge.gateway",
                                        "stamp_ns": stamp_ns,
                                        "quiet_samples": self.quiet_samples,
                                        "gateway_operation_id": gw_op,
                                        "data": {
                                            "odom_stamp_ns": stamp_ns,
                                            "pose": [round(self.x, 4), round(self.y, 4), round(self.yaw, 4)],
                                            "stop_evidence": {
                                                "quiet_samples": self.quiet_samples,
                                                "accepted_samples": self.quiet_samples,
                                                "quiet_acquisition_ms": round(quiet_ms, 1),
                                                "quiet_arrival_ms": round(quiet_ms, 1),
                                                "last_linear_mps": round(abs(self.v), 4),
                                                "last_angular_rad_s": round(abs(self.w), 4),
                                                "authority_released": True,
                                            },
                                        },
                                    }
                                    self.action_results[gw_op] = res
                                    self.action_results[rec["mission_id"]] = res
                                    self.motion_events.append(res)
                                    self._emit_event("action.result", rec["detail"], operation_id=gw_op, mission_id=rec["mission_id"], data=res)
                                    self.active_mission_id = None
                                    self.active_waypoints = []
                                    self.planned_path = []
                            else:
                                self.quiet_samples = 0

                dv = max(-4.2 * dt, min(3.4 * dt, cmd_v - self.v))
                dw = max(-6.5 * dt, min(6.5 * dt, cmd_w - self.w))
                self.v = 0.0 if abs(self.v + dv) < 1e-4 and cmd_v == 0.0 else self.v + dv
                self.w = 0.0 if abs(self.w + dw) < 1e-4 and cmd_w == 0.0 else self.w + dw

                nx = self.x + self.v * math.cos(self.yaw) * dt
                ny = self.y + self.v * math.sin(self.yaw) * dt
                nyaw = math.remainder(self.yaw + self.w * dt, math.tau)
                if (nx, ny) != (self.x, self.y) and any(
                    self.field.is_occupied(nx + ox, ny + oy)
                    for ox, oy in ((0.0, 0.0), (0.18, 0.0), (-0.18, 0.0), (0.0, 0.18), (0.0, -0.18))
                ):
                    self.contacts += 1
                    self.v = 0.0
                else:
                    self.x, self.y, self.yaw = nx, ny, nyaw
                self._record_trail()
                scan_tick = (scan_tick + 1) % 4
                if scan_tick == 0:
                    self._update_scan()
            time.sleep(dt)

    # --- CoreHttpBridge API ---
    def odometry_payload(self) -> dict:
        with self.lock:
            now_ns = time.time_ns()
            frame = "unrelated_frame" if self.pose_mode == "wrong" else "odom"
            return {
                "source": "las_physics_twin/odom",
                "frame": frame,
                "stamp_ns": now_ns,
                "stamp": {"sec": now_ns // 10**9, "nanosec": now_ns % 10**9},
                "x": round(self.x, 4),
                "y": round(self.y, 4),
                "yaw": round(self.yaw, 4),
                "speed": round(self.v, 4),
                "yaw_rate": round(self.w, 4),
            }

    def submit_mission(self, mission_id: str, waypoints: list[list[float]], continuous: bool = False) -> dict:
        with self.lock:
            existing = self.missions.get(mission_id)
            if existing is not None:
                return {"accepted": True, "state": existing["state"], "detail": existing["detail"]}
            if self.active_mission_id is not None:
                return {"accepted": False, "state": "REJECTED", "detail": "base occupied by active mission"}
            pts = [[float(p[0]), float(p[1])] for p in waypoints]
            rec = {
                "mission_id": mission_id,
                "state": "RUNNING",
                "detail": f"执行 {len(pts)} 个目标点",
                "verified_count": 0,
                "points": [],
                "waypoints": pts,
                "continuous": bool(continuous),
                "created_at": time.time(),
            }
            self.missions[mission_id] = rec
            self.active_mission_id = mission_id
            self.active_waypoints = list(pts)
            self.wp_index = 0
            self.verified_points = []
            self.quiet_samples = 0
            self.motion_count += 1
            self.planned_path = [[round(self.x, 3), round(self.y, 3)]] + [[round(p[0], 3), round(p[1], 3)] for p in pts]
            self._save_mission(rec)
            self._emit_event("operation.changed", f"运动许可更新: {mission_id}", operation_id=mission_id, mission_id=mission_id, data={"id": mission_id, "waypoints": pts})
            return {"accepted": True, "state": "RUNNING", "detail": rec["detail"]}

    def get_mission(self, mission_id: str) -> dict:
        with self.lock:
            rec = self.missions.get(mission_id)
            if rec is None:
                return {"found": False, "state": "", "detail": "", "verified_count": 0, "points": []}
            return {
                "found": True,
                "state": rec["state"],
                "detail": rec["detail"],
                "verified_count": rec["verified_count"],
                "points": list(rec["points"]),
            }

    def cancel_mission(self, mission_id: str) -> dict:
        with self.lock:
            rec = self.missions.get(mission_id)
            if rec is None:
                return {"accepted": False, "state": "NOT_FOUND", "detail": "mission not found"}
            if rec["state"] == "RUNNING":
                rec["state"] = "CANCELING"
                rec["detail"] = "正在平顺刹停"
                self.quiet_samples = 0
                self._save_mission(rec)
            return {"accepted": True, "state": rec["state"], "detail": rec["detail"]}

    # --- Survey Rover Interface ---
    def snapshot(self):
        with self.lock:
            if self.pose_mode == "missing":
                self.observation_issue = "pose_unavailable"
                return None
            if self.pose_mode == "wrong":
                self.observation_issue = "pose_frame_mismatch"
                return {
                    "stamp": time.time_ns(),
                    "grid": self.grid,
                    "pose": {"x": self.x, "y": self.y, "yaw": self.yaw, "v": self.v, "w": self.w, "speed": abs(self.v), "yaw_rate": self.w, "frame": "unrelated_frame", "child_frame": "base_link"},
                    "scan_m": min(self.last_scan_ranges) if self.last_scan_ranges else 2.0,
                    "map_source": "las_twin",
                    "pose_source": "las_twin",
                    "map_epoch_ns": 1,
                    "map_owner": "las_twin",
                    "pose_owner": "las_twin",
                    "clock_domain": "ros_system_time",
                    "ros_now_ns": time.time_ns(),
                    "map_header_ns": time.time_ns(),
                    "pose_header_ns": time.time_ns(),
                    "scan_stamp_ns": time.time_ns(),
                    "pose_stamp_ns": time.time_ns(),
                    "localization": None,
                    "base_tracking": None,
                    "local_observation": None,
                }
            self.observation_issue = None
            now_ns = time.time_ns()
            return {
                "stamp": now_ns,
                "grid": self.grid,
                "pose": {"x": self.x, "y": self.y, "yaw": self.yaw, "v": self.v, "w": self.w, "speed": abs(self.v), "yaw_rate": self.w, "frame": "odom", "child_frame": "base_link"},
                "scan_m": min(self.last_scan_ranges) if self.last_scan_ranges else 2.0,
                "map_source": "las_twin",
                "pose_source": "las_twin",
                "map_epoch_ns": 1,
                "map_owner": "las_twin",
                "pose_owner": "las_twin",
                "clock_domain": "ros_system_time",
                "ros_now_ns": now_ns,
                "map_header_ns": now_ns,
                "pose_header_ns": now_ns,
                "scan_stamp_ns": now_ns,
                "pose_stamp_ns": now_ns,
                "localization": None,
                "base_tracking": None,
                "local_observation": None,
            }

    def begin(self, *, require_reset=False):
        return time.time_ns()

    def review_window(self):
        return [], time.time_ns()

    def latest_raw_scan(self):
        with self.lock:
            return {"stamp_ns": time.time_ns(), "ranges": list(self.last_scan_ranges)}

    class _ReplyObj:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    def dispatch(self, op, goal):
        res = self.submit_mission(op, [[float(goal[0]), float(goal[1])]], continuous=False)
        return self._ReplyObj(**res)

    def dispatch_path(self, op, points):
        res = self.submit_mission(op, [[float(p[0]), float(p[1])] for p in points], continuous=True)
        return self._ReplyObj(**res)

    def status(self, op):
        res = self.get_mission(op)
        pts = [self._ReplyObj(x=p[0], y=p[1]) for p in res["points"]]
        return self._ReplyObj(found=res["found"], state=res["state"], detail=res["detail"], verified_count=res["verified_count"], points=pts, evidence=pts)

    def stop(self, op):
        res = self.cancel_mission(op)
        return self._ReplyObj(**res)


class CoreBridgeHTTP(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, twin: LasPhysicsTwin):
        self.twin = twin
        super().__init__(addr, CoreBridgeHandler)


class CoreBridgeHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def do_GET(self):
        url = urlsplit(self.path)
        twin: LasPhysicsTwin = self.server.twin
        if url.path == "/v1/health":
            self._send(200, {"status": "ok", "engine": "las_physics_twin"})
            return
        if url.path == "/v1/odometry":
            if twin.pose_mode == "missing":
                self._send(503, {"code": "tool.odom_stale", "detail": "odom unavailable"})
                return
            self._send(200, twin.odometry_payload())
            return
        if url.path.startswith("/v1/missions/"):
            mid = unquote(url.path[len("/v1/missions/"):])
            self._send(200, twin.get_mission(mid))
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        url = urlsplit(self.path)
        twin: LasPhysicsTwin = self.server.twin
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if url.path == "/v1/missions/submit":
            res = twin.submit_mission(body["mission_id"], body["waypoints"], body.get("continuous", False))
            self._send(200, res)
            return
        if url.path.startswith("/v1/missions/") and url.path.endswith("/cancel"):
            mid = unquote(url.path[len("/v1/missions/"):-len("/cancel")])
            res = twin.cancel_mission(mid)
            self._send(200, res)
            return
        self._send(404, {"error": "not found"})


def build_las_semantic_map(
    endpoints: dict,
    survey: Survey,
    grid: dict,
    revision_tag: str,
    field: RealLasFieldTwinData,
    walk_graph: dict,
):
    """Publish the REAL 4-zone, 11-facility outdoor LAS semantic scene graph (from SDD-082)."""
    observations = []
    for idx, fac in enumerate(WORLD_STATIC_FACILITIES):
        ax, ay = fac["anchor"]
        if field.is_occupied(ax, ay):
            raise RuntimeError(f"Outdoor LAS facility {fac['label']} at ({ax}, {ay}) is occupied")
        for view_idx, (dx, dy, yaw_v) in enumerate(((-1.2, -0.4, 0.3), (0.4, -1.2, 1.3))):
            digest = hashlib.sha256(f"{revision_tag}/{view_idx}/{idx}/{fac['key']}/{ax}/{ay}".encode()).hexdigest()
            row = {
                "label": fac["label"],
                "category": fac["category"],
                "point": [ax, ay],
                "pose": [round(ax + dx, 3), round(ay + dy, 3), yaw_v],
                "source_id": "las.d435.front",
                "source_kind": "outdoor_rgbd_lidar_sign",
                "frame": "odom",
                "confidence": 0.96,
                "stamp_s": 100.0 + view_idx * 1.5 + idx * 0.2,
                "evidence_ref": digest,
                "environment": "outdoor",
                "aliases": list(fac.get("aliases") or []),
                "attributes": list(fac.get("attributes") or []),
            }
            if fac.get("ocr_text"):
                row["ocr_text"] = fac["ocr_text"]
            observations.append(row)

    assessed = endpoints["/semantic"]({
        "grid": grid,
        "map_id": "real-las-outdoor-field",
        "frame": "odom",
        "observations": observations,
        "multi_instance": True,
        "pose": list(START_POSE[:2]),
        "bounds": list(ROI_BOUNDS),
        "footprint_radius": 0.22,
        "zones": OUTDOOR_ZONES,
        "walk_graph": walk_graph,
    })
    candidates = assessed["candidates"]
    confirmed = [c for c in candidates if c.get("state") == "confirmed"]
    if len(confirmed) < len(WORLD_STATIC_FACILITIES):
        raise RuntimeError(
            f"Expected {len(WORLD_STATIC_FACILITIES)} confirmed outdoor LAS facilities, got {len(confirmed)}"
        )
    published = endpoints["/publish"]({
        "map_id": "real-las-outdoor-field",
        "operation_id": f"real-las-outdoor-field/{revision_tag}",
        "robot_id": "las-field-twin",
        "calibration_id": "lingao.d435_mid360.20261203",
        "stamp_ns": time.time_ns(),
        "state": "COMPLETE",
        "reason": f"Real outdoor 332M-point LAS campus map ({revision_tag})",
        "grid": grid,
        "semantic": confirmed,
        "scene_graph": assessed["scene_graph"],
        "walk_graph": walk_graph,
        "corridor_graph": False,
        "enu_origin": list(field.origin_lla),
        "bounds": list(ROI_BOUNDS),
    })
    ref = published["map_ref"]
    survey.register_hd_map({"map_ref": ref, "promote": True})
    return {
        "map_ref": ref,
        "landmarks": [
            {k: m[k] for k in ("entity_id", "name", "ocr_text", "category", "zone_label", "anchor", "entrance_pose", "state") if k in m}
            for m in confirmed
        ],
        "scene_graph": assessed["scene_graph"],
        "walk_graph": walk_graph,
    }


class ConsoleSiteState:
    """Bridges production Console web assets with real Agent, Survey, History SQLite, and True-Color LAS Twin."""

    def __init__(
        self,
        work: Path,
        twin: LasPhysicsTwin,
        rgb_cloud: LasRgbPointCloud,
        survey: Survey,
        providers: dict,
        agent_url: str,
        survey_url: str,
        publication: dict,
    ):
        self.work = work
        self.twin = twin
        self.rgb_cloud = rgb_cloud
        self.survey = survey
        self.providers = providers
        self.agent_url = agent_url
        self.survey_url = survey_url
        self.publication = publication
        self.observe_only = False
        self.calibration_board = {
            "board_id": "LINGAO-4HOLE-2026A",
            "markerEdge": 120.0,
            "markerX": 420.0,
            "markerY": 300.0,
            "holeDiameter": 160.0,
            "holeX": 400.0,
            "holeY": 280.0,
        }
        self.history = console_history.History(work / "console-history.db")
        self.session_id = "prelaunch-field-las-session"
        self.synced_task_events: set[tuple[str, int]] = set()
        self.twin.event_listeners.append(self.on_twin_event)
        self.log_event("console.started", "真实外场 3.32 亿点 LAS 仿真观测台已启动", source="edge_console")

    def on_twin_event(self, kind, detail, *, level="info", operation_id=None, mission_id=None, data=None):
        self.log_event(kind, detail, level=level, source="edge_gateway", operation_id=operation_id, mission_id=mission_id, data=data)

    def log_event(self, kind, detail, *, level="info", source="edge_console", operation_id=None, mission_id=None, task_id=None, trace_id=None, code=None, data=None):
        snap = self.build_state_snapshot(include_grid=False)
        snap["session_id"] = self.session_id
        self.history.record(
            snap,
            kind=kind,
            source=source,
            detail=detail,
            level=level,
            mission_id=mission_id,
            operation_id=operation_id,
            data=data or {},
            trace={
                "task_id": task_id,
                "trace_id": trace_id or task_id,
                "code": code or kind,
                "module": source,
                "layer": "console" if source == "edge_console" else "execution",
            },
        )

    def list_tasks(self, limit: int = 120) -> list[dict]:
        db_path = self.work / "tasks" / "tasks.db"
        if not db_path.is_file():
            return []
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT id, text, state, detail, provider, created, updated FROM tasks ORDER BY rowid DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []

    def sync_agent_events(self):
        for row in self.list_tasks(120):
            tid = row.get("id")
            if not tid:
                continue
            c2, detail = http_json("GET", f"{self.agent_url}/agent/tasks?id={tid}&limit=60")
            if c2 != 200 or not isinstance(detail, dict):
                continue
            for ev in detail.get("events", []):
                seq = int(ev.get("seq") or 0)
                key = (tid, seq)
                if key in self.synced_task_events:
                    continue
                self.synced_task_events.add(key)
                kind = f"agent.{ev.get('kind', 'event')}"
                level = "warn" if ev.get("kind") in ("blocked", "error", "timeout") else "info"
                snap = self.build_state_snapshot(include_grid=False)
                snap["session_id"] = self.session_id
                self.history.record(
                    snap,
                    kind=kind,
                    source="mission_agent/tasks",
                    detail=str(ev.get("detail") or kind),
                    level=level,
                    mission_id=ev.get("operation_id"),
                    operation_id=ev.get("operation_id"),
                    data={"payload": ev.get("payload")},
                    trace={
                        "event_id": ev.get("event_id"),
                        "task_id": tid,
                        "trace_id": detail.get("trace_id") or tid,
                        "module": "agent",
                        "layer": "task",
                        "code": kind,
                    },
                )

    def _live_rtk_frame(self, x: float, y: float) -> dict:
        gz = float(self.twin.field.ground_z(x, y))
        lat, lon, alt = enu_to_lla(x, y, 0.0, self.twin.field.origin_lla)
        raw_q, raw_sats, raw_hdop = self.twin.field.gnss_regime(x, y)
        if raw_q == 0:
            # Building facade shadow -> FAST-LIVO2 INDOOR_ODOM_HOLD retains fused global solution
            fix_q, sats, hdop, q_label, align_mode = 4, max(raw_sats, 12), 1.15, "RTK_FUSED · 建筑遮挡惯导保持", "INDOOR_ODOM_HOLD"
        elif raw_q == 5:
            fix_q, sats, hdop, q_label, align_mode = 5, raw_sats, raw_hdop, "RTK_FLOAT · 树荫融合", "GNSS_FUSED"
        else:
            fix_q, sats, hdop, q_label, align_mode = 4, raw_sats, raw_hdop, "RTK_FIXED · 厘米级", "GNSS_FUSED"
        return {
            "sensor": "rtk",
            "topic": "/rtk/gngga",
            "fresh": bool(self.twin.gnss_available),
            "age_s": 0.12 if self.twin.gnss_available else 9.9,
            "stamp_ns": time.time_ns(),
            "rtk": {
                "latitude": round(float(lat), 7),
                "longitude": round(float(lon), 7),
                "altitude_m": round(float(alt + gz), 2),
                "fix_quality": fix_q if self.twin.gnss_available else 0,
                "quality_label": q_label if self.twin.gnss_available else "无定位",
                "satellites": sats if self.twin.gnss_available else 0,
                "hdop": hdop if self.twin.gnss_available else 99.9,
            },
            "alignment": {
                "mode": align_mode,
                "drift_correction_m": 0.018,
                "drift_yaw_deg": 0.4,
            },
        }

    def build_state_snapshot(self, include_grid: bool = True) -> dict:
        now = time.time()
        now_ns = time.time_ns()
        twin = self.twin
        with twin.lock:
            pose_fresh = twin.pose_mode != "missing"
            frame = "unrelated_frame" if twin.pose_mode == "wrong" else "odom"
            x, y, yaw, v, w = twin.x, twin.y, twin.yaw, twin.v, twin.w
            ranges = list(twin.last_scan_ranges) or [8.0] * 90
            trail = list(twin.trail)
            planned = list(twin.planned_path)
            active_op = twin.active_mission_id

        def sector_min(start_deg, end_deg):
            vals = []
            n = len(ranges)
            for i, r in enumerate(ranges):
                ang = (i / n) * 360.0
                if ang > 180.0:
                    ang -= 360.0
                if start_deg <= ang <= end_deg and math.isfinite(r):
                    vals.append(r)
            return round(min(vals), 2) if vals else 4.0

        front_clr = sector_min(-35, 35)
        left_clr = sector_min(55, 125)
        right_clr = sector_min(-125, -55)
        rear_clr = min(sector_min(145, 180), sector_min(-180, -145))

        ref = self.publication["map_ref"]
        landmarks = self.publication["landmarks"]
        sem_digest = hashlib.sha256(json.dumps(ref, sort_keys=True).encode()).hexdigest()
        prior_nodes = [
            {
                "id": m["entity_id"],
                "label": m["name"],
                "xy": list(m["anchor"][:2]),
                "kind": m.get("category") or "landmark",
                "zone_label": m.get("zone_label") or "",
            }
            for m in landmarks
        ]
        zones_doc = []
        for z in OUTDOOR_ZONES:
            poly = z["polygon"]
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            zones_doc.append({
                "id": z["zone_id"],
                "label": z["name"],
                "kind": "outdoor",
                "bounds": [min(xs), min(ys), max(xs), max(ys)],
            })
        wg = self.publication.get("walk_graph") or {}
        semantics_doc = {
            "schema_version": 1,
            "id": ref["id"],
            "revision": ref["revision"],
            "digest": sem_digest,
            "source": "real-las-outdoor-scene-graph",
            "frame": "odom",
            "zones": zones_doc,
            "features": [],
            "nodes": prior_nodes,
            "edges": (wg.get("edges") or [])[:120],
        }

        if include_grid:
            colored_lidar, rgbd_cloud, cloud_3d = self.rgb_cloud.extract_cockpit_clouds(x, y, yaw, now_ns)
            d435_bmp = self.rgb_cloud.render_d435_camera_bmp(x, y, yaw)
        else:
            colored_lidar, rgbd_cloud, cloud_3d = None, None, []
            d435_bmp = self.rgb_cloud._cam_cache_bmp or self.rgb_cloud.render_d435_camera_bmp(x, y, yaw)

        obs_rows = []
        for idx, m in enumerate(landmarks):
            obs_rows.append({
                "label": m["name"],
                "entity_id": m["entity_id"],
                "map_id": ref["id"],
                "map_revision": ref["revision"],
                "point": list(m["anchor"][:2]),
                "frame": "odom",
                "source_id": "las.d435.front",
                "source_kind": "outdoor_rgbd_lidar_sign",
                "topic": "/prelaunch/semantic/observation",
                "stamp_s": now - 0.15,
                "confidence": 0.96,
                "evidence_ref": hashlib.sha256(f"obs/{ref['revision']}/{idx}".encode()).hexdigest(),
            })

        odom_data = {"x": x, "y": y, "z": 0.0, "yaw": yaw, "v": v, "w": w, "frame": frame, "child_frame": "base_link"}
        map_data = None
        if include_grid:
            g = twin.grid
            map_data = {
                "frame": g["frame"],
                "width": g["width"],
                "height": g["height"],
                "resolution": g["resolution"],
                "origin_x": g["origin"][0],
                "origin_y": g["origin"][1],
                "origin_yaw": g["origin"][2],
                "cells": g["cells"],
            }

        rtk_frame = self._live_rtk_frame(x, y)
        rgb_preview_obj = {
            "bmp_base64": d435_bmp,
            "width": 192,
            "height": 128,
            "source_width": 640,
            "source_height": 480,
            "topic": "/camera/color/image_raw",
            "stamp_ns": str(now_ns),
        }

        cockpit_doc = {
            "body_frame": "base_link",
            "calibration_state": "calibrated",
            "calibration": {
                "state": "calibrated",
                "revision": "lingao.d435_mid360.20261203",
                "holdout_rms_mm": 13.1,
                "history_count": 2,
                "age_days": 4,
                "recalibration_interval_days": 30,
                "intrinsics_source": "camera_info",
                "extrinsics_source": "field_holdout_verified",
                "rgb_lidar_fused": True,
                "short_status": "真实外场 3.32 亿点 LAS 激光真彩已融合",
            },
            "slam_map": {
                "fast_livo2_active": True,
                "mode": "FAST_LIVO2_RTK_ALIGNED",
                "engine": "cpp_O3",
                "map_hz": 5.0,
                "scan_hz": 10.0,
                "lidar_proc_ms": 1.4,
                "map_proc_us": 420,
            },
            "active_scan_sources": ["front_mid360", "rear_mid360", "d435", "rtk"],
            "perimeter_m": {"front": front_clr, "left": left_clr, "right": right_clr, "rear": rear_clr},
            "cloud_3d": cloud_3d,
            "semantic_observations": obs_rows,
            "rgb_preview": rgb_preview_obj,
            "lidar_color_image": rgb_preview_obj,
            "hotspots": {
                "d435": {"fresh": True, "rgb_fresh": True, "depth_fresh": True, "cloud_fresh": True, "topic": "/camera/color/image_raw"},
                "front_mid360": {"fresh": True, "topic": "/livox/lidar_front"},
                "rear_mid360": {"fresh": True, "topic": "/livox/lidar_rear"},
                "imu": {"fresh": True, "topic": "/imu/data"},
                "rtk": {
                    "fresh": bool(twin.gnss_available),
                    "topic": "/rtk/gngga",
                    "lat": rtk_frame["rtk"]["latitude"],
                    "lon": rtk_frame["rtk"]["longitude"],
                    "alt": rtk_frame["rtk"]["altitude_m"],
                },
                "chassis": {"fresh": True, "topic": "/odom", "battery_v": 25.4, "battery_pct": 89},
            },
        }
        if colored_lidar is not None:
            cockpit_doc["colored_lidar_cloud"] = colored_lidar
        if rgbd_cloud is not None:
            cockpit_doc["rgbd_cloud"] = rgbd_cloud

        return {
            "environment": "simulation",
            "robot_id": "real-las-outdoor-field",
            "task_proxy_mode": "observe" if self.observe_only else "agent",
            "calibration_status_available": True,
            "now": now,
            "session_id": self.session_id,
            "cursor": self.history.cursor,
            "active_operation": active_op,
            "trail": trail,
            "planned_path": {"frame": "odom", "points": planned, "source": "/edge/planned_path"} if planned else None,
            "sources": {
                "operation": {"available": True, "fresh": True, "received_at": now, "ttl_s": 1.5,
                              "topic": "/edge/active_operation", "data": {"id": active_op or "idle"}},
                "pose": {"available": pose_fresh, "fresh": pose_fresh, "stamp_s": now, "received_at": now, "age_s": 0.05 if pose_fresh else 9.9, "ttl_s": 1.5, "rate_hz": 20.0, "topic": "/edge/perception/pose", "data": odom_data if pose_fresh else None},
                "odom": {"available": pose_fresh, "fresh": pose_fresh, "stamp_s": now, "received_at": now, "age_s": 0.05 if pose_fresh else 9.9, "ttl_s": 1.5, "rate_hz": 20.0, "topic": "/odom", "data": odom_data if pose_fresh else None},
                "scan": {"available": True, "fresh": True, "stamp_s": now, "received_at": now, "age_s": 0.08, "ttl_s": 1.5, "rate_hz": 10.0, "topic": "/scan", "data": {"frame": "laser_link", "mounted_frame": "base_link", "mount": {"x": 0.16, "y": 0.0, "z": 0.34, "yaw": 0.0}, "range_min": 0.15, "range_max": 14.0, "angle_min": -math.pi, "angle_max": math.pi, "angle_increment": math.tau / len(ranges), "ranges": ranges, "intensities": []}},
                "imu": {"available": True, "fresh": True, "stamp_s": now, "received_at": now, "age_s": 0.02, "ttl_s": 1.0, "rate_hz": 50.0, "topic": "/imu/data", "data": {"frame": "imu_link", "yaw": yaw, "angular_z": w, "linear_x": 0.0, "linear_y": 0.0}},
                "map": {"available": True, "fresh": True, "stamp_s": now, "received_at": now, "age_s": 0.2, "ttl_s": 5.0, "rate_hz": 4.0, "topic": "/map", "data": map_data},
                "semantics": {"available": True, "fresh": True, "stamp_s": now, "received_at": now, "age_s": 0.1, "ttl_s": 5.0, "rate_hz": 2.0, "topic": "/prelaunch/semantics", "data": semantics_doc},
                "perception": {"available": True, "fresh": True, "stamp_s": now, "received_at": now, "age_s": 0.1, "ttl_s": 2.0, "topic": "/edge/perception/status", "data": {"mode": "las_3d_rgb_fusion"}},
            },
            "cockpit": cockpit_doc,
            "interactions": {"pending": [], "history": []},
        }

    def build_session_doc(self, task_id: str | None, trace_id: str | None) -> dict:
        self.sync_agent_events()
        code, task = http_json("GET", f"{self.agent_url}/agent/tasks?id={task_id}&limit=60") if task_id else (404, None)
        task_obj = task if code == 200 and isinstance(task, dict) else None
        tid = (task_obj or {}).get("id") or task_id
        tr_id = (task_obj or {}).get("trace_id") or trace_id or tid
        filters = {"task_id": tid} if tid else {"trace_id": tr_id}
        page = self.history.page(None, None, 200, filters)
        events = page.get("events", [])
        selected_events, truncated, _ = select_events(events, (task_obj or {}).get("state", "UNKNOWN"))
        context = {
            "scope": {"task_id": tid, "trace_id": tr_id},
            "task": task_obj,
            "related_tasks": [],
            "related_tasks_has_more": False,
            "notes": [],
        }
        coverage = {
            "archived_events": len(events),
            "through_seq": events[-1]["seq"] if events else self.history.cursor,
            "truncated": truncated,
            "notes": [],
        }
        return project_session(context, selected_events, coverage)


class PrelaunchConsoleHTTP(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, site: ConsoleSiteState):
        self.site = site
        super().__init__(addr, PrelaunchConsoleHandler)


class PrelaunchConsoleHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "console/web"), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code: int, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def _proxy(self, method: str, base_url: str, path_with_query: str, body=None):
        code, obj = http_json(method, base_url + path_with_query, body, timeout=15.0)
        self._send_json(code, obj)

    def do_POST(self):
        url = urlsplit(self.path)
        site: ConsoleSiteState = self.server.site
        body = self._read_body()
        if url.path in ("/agent/tasks", "/agent/retry", "/agent/pause", "/agent/resume"):
            if site.observe_only:
                self._send_json(403, {"code": "console.observe_only", "observe_only": True, "error": "当前工作台是只读观测台，未连接任务代理，不能下发任务。"})
                return
            code, obj = http_json("POST", site.agent_url + url.path, body, timeout=15.0)
            if code < 300:
                site.log_event(
                    f"console.{url.path.split('/')[-1]}",
                    f"前端操作 {url.path}: {obj.get('id', '')}",
                    task_id=obj.get("id"),
                    trace_id=obj.get("trace_id"),
                    data={"path": url.path, "state": obj.get("state")},
                )
            self._send_json(code, obj)
            return
        if url.path == "/api/scan-session":
            self._proxy("POST", site.survey_url, "/scan-session", body)
            return
        if url.path == "/api/scene-availability":
            self._proxy("POST", site.survey_url, "/scene-availability", body)
            return
        if url.path == "/api/calibration-board-geometry":
            site.calibration_board.update(body)
            self._send_json(200, {"status": "saved", "board": site.calibration_board})
            return
        if url.path == "/api/collab-eval/import":
            svc = resolve_console_collab_service(site)
            status_code, resp = svc.handle_post(url.path, body)
            self._send_json(status_code, resp)
            return
        if url.path == "/fixture/control":
            if "pose" in body:
                site.twin.pose_mode = str(body["pose"])
            if "gnss_available" in body:
                site.twin.gnss_available = bool(body["gnss_available"])
            if "observe_only" in body:
                site.observe_only = bool(body["observe_only"])
            if "revision" in body:
                site.publication = build_las_semantic_map(
                    site.providers,
                    site.survey,
                    site.twin.grid,
                    str(body["revision"]),
                    site.twin.field,
                    site.publication["walk_graph"],
                )
            self._send_json(200, {
                "ok": True,
                "pose_mode": site.twin.pose_mode,
                "observe_only": site.observe_only,
                "map_ref": site.publication["map_ref"],
                "landmarks": site.publication["landmarks"],
            })
            return
        self._send_json(404, {"error": "unknown endpoint"})

    def do_GET(self):
        url = urlsplit(self.path)
        params = parse_qs(url.query, keep_blank_values=True)
        site: ConsoleSiteState = self.server.site
        path_q = url.path + (f"?{url.query}" if url.query else "")

        if url.path == "/fixture/facts":
            site.sync_agent_events()
            tasks = site.list_tasks(120)
            with site.twin.lock:
                pose = [round(site.twin.x, 4), round(site.twin.y, 4)]
                speed = [round(site.twin.v, 4), round(site.twin.w, 4)]
                contacts = site.twin.contacts
                missions = list(site.twin.missions.values())
                motion_count = site.twin.motion_count
            self._send_json(200, {
                "pose": pose,
                "speed": speed,
                "pose_mode": site.twin.pose_mode,
                "valid_pose": site.twin.pose_mode == "fresh",
                "contacts": contacts,
                "motion_count": motion_count,
                "missions": missions,
                "tasks": tasks,
                "map_ref": site.publication["map_ref"],
                "landmarks": site.publication["landmarks"],
            })
            return

        if url.path in ("/agent/tasks", "/agent/capabilities", "/agent/plugins", "/agent/services", "/agent/skills"):
            self._proxy("GET", site.agent_url, path_q)
            return

        if url.path == "/api/state":
            self._send_json(200, site.build_state_snapshot(include_grid=True))
            return

        if url.path == "/api/task-detail":
            self._proxy("GET", site.agent_url, "/agent/tasks" + (f"?{url.query}" if url.query else ""))
            return

        if url.path in ("/api/review/tasks", "/api/sessions"):
            site.sync_agent_events()
            state_f = params.get("state", ["all"])[0]
            limit = int(params.get("limit", ["50"])[0])
            all_tasks = site.list_tasks(120)
            counts = {
                "all": len(all_tasks),
                "active": sum(1 for t in all_tasks if t.get("state") in ("PLANNING", "RUNNING", "WAITING", "PAUSED")),
                "succeeded": sum(1 for t in all_tasks if t.get("state") == "SUCCEEDED"),
                "issues": sum(1 for t in all_tasks if t.get("state") in ("BLOCKED", "FAILED", "RECOVERY_REQUIRED", "REJECTED", "CANCELED")),
            }
            if state_f == "active":
                filtered = [t for t in all_tasks if t.get("state") in ("PLANNING", "RUNNING", "WAITING", "PAUSED")]
            elif state_f == "succeeded":
                filtered = [t for t in all_tasks if t.get("state") == "SUCCEEDED"]
            elif state_f == "issues":
                filtered = [t for t in all_tasks if t.get("state") in ("BLOCKED", "FAILED", "RECOVERY_REQUIRED", "REJECTED", "CANCELED")]
            else:
                filtered = all_tasks
            self._send_json(200, {"tasks": filtered[:limit], "counts": counts, "has_more": len(filtered) > limit, "next_before": None})
            return

        if url.path == "/api/session":
            tid = params.get("task_id", [None])[0]
            tr_id = params.get("trace_id", [None])[0]
            fmt = params.get("format", ["json"])[0]
            doc = site.build_session_doc(tid, tr_id)
            if fmt == "markdown":
                md = doc["markdown"].encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Length", str(len(md)))
                self.end_headers()
                self.wfile.write(md)
            else:
                self._send_json(200, doc)
            return

        if url.path == "/api/task-context":
            tid = params.get("task_id", [None])[0]
            tr_id = params.get("trace_id", [None])[0]
            doc = site.build_session_doc(tid, tr_id)
            self._send_json(200, {"scope": doc["scope"], "task": doc["task"], "events": site.history.page(None, None, 80, {"task_id": tid} if tid else {}).get("events", [])})
            return

        if url.path == "/api/exploration-mission":
            view = params.get("view", [""])[0]
            query = "?view=published" if view == "published" else ""
            code, data = http_json("GET", site.survey_url + "/status" + query)
            if code == 200 and isinstance(data, dict):
                ref = site.publication["map_ref"]
                mission = data.get("mission") or {}
                if view == "published":
                    mission = dict(mission)
                    mission["map_ref"] = ref
                    mission["landmarks"] = site.publication["landmarks"]
                    mission["scene_graph"] = site.publication["scene_graph"]
                    mission["grid"] = site.build_state_snapshot(True)["sources"]["map"]["data"]
                    wg = site.publication["walk_graph"]
                    mission["map_atlas"] = {
                        "landmarks": [
                            {
                                "id": m["entity_id"],
                                "name": m["name"],
                                "label": m["name"],
                                "xy": list(m["anchor"][:2]),
                                "status": "confirmed",
                                "category": m.get("category") or "landmark",
                                "zone_label": m.get("zone_label") or "",
                                "ocr_text": m.get("ocr_text"),
                            }
                            for m in site.publication["landmarks"]
                        ],
                        "topology": {
                            "nodes": wg.get("nodes") or [],
                            "edges": wg.get("edges") or [],
                            "structures": [
                                {
                                    "id": z["zone_id"],
                                    "label": z["name"],
                                    "kind": "outdoor",
                                    "polygon": z["polygon"],
                                    "loop_traversable": False,
                                }
                                for z in OUTDOOR_ZONES
                            ],
                        },
                    }
                    data["mission"] = mission
                elif isinstance(mission, dict):
                    op_id = mission.get("motion_operation_id") or mission.get("operation_id")
                    if op_id and op_id in site.twin.action_results:
                        res = site.twin.action_results[op_id]
                        mission["stop_witness"] = {
                            "verified": bool(res.get("stopped")),
                            "task_id": mission.get("task_id"),
                            "tool_operation_id": mission.get("operation_id"),
                            "operation_id": op_id,
                            "gateway_operation_id": res.get("gateway_operation_id"),
                            "source": res.get("source"),
                            "quiet_samples": res.get("quiet_samples"),
                            "stamp_ns": str(res.get("stamp_ns")),
                        }
            self._send_json(code, data)
            return

        if url.path == "/api/scan-session":
            self._proxy("GET", site.survey_url, "/scan-session" + (f"?{url.query}" if url.query else ""))
            return

        if url.path == "/api/events":
            site.sync_agent_events()
            filters = {k: params[k][0] for k in ("kind", "mission_id", "operation_id", "level", "source", "task_id", "trace_id", "module", "code") if k in params and params[k][0]}
            limit = int(params.get("limit", ["80"])[0])
            after = int(params["after"][0]) if "after" in params and params["after"][0] else None
            before = int(params["before"][0]) if "before" in params and params["before"][0] else None
            self._send_json(200, site.history.page(after, before, limit, filters))
            return

        if url.path == "/api/event-stats":
            site.sync_agent_events()
            self._send_json(200, site.history.stats({}, None))
            return

        if url.path == "/api/history":
            self._send_json(200, site.history.retention())
            return

        if url.path.startswith("/api/collab-eval/"):
            site.sync_agent_events()
            svc = resolve_console_collab_service(site)
            status_code, payload, extra_headers = svc.handle_get(url.path, params, history=site.history)
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(raw)
            return

        if url.path == "/api/replay":
            at = int(params.get("at", ["1"])[0])
            frame = site.history.replay(at)
            self._send_json(200 if frame else 404, frame or {"error": "event not found"})
            return

        if url.path == "/api/export":
            site.sync_agent_events()
            chunks = list(site.history.export({}, include_snapshot=False))
            raw = b"".join(chunks)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="edge-events.ndjson"')
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if url.path == "/api/calibration-status":
            self._send_json(200, {
                "state": "VERIFIED",
                "revision": "lingao.d435_mid360.20261203",
                "method": "four_hole_rgbd_lidar",
                "robot_id": "real-las-outdoor-field",
                "environment": "simulation",
                "message": "前向 Mid-360 与 D435 外参已通过留出核验（RMS 13.1 mm）",
                "board": site.calibration_board,
                "holdout": {"rms_mm": 13.1, "poses_verified": 4, "max_angle_deg": 2.1},
            })
            return

        if url.path == "/api/calibration-clock":
            self._send_json(200, {
                "state": "VERIFIED",
                "revision": "clock.20261203",
                "sources": {"front_mid360": {"offset_ns": 1_200_000, "uncertainty_ns": 250_000}},
                "message": "时间同步已验证",
            })
            return

        if url.path in ("/api/calibration-workbench", "/api/calibration-motion-preflight", "/api/calibration-live-frame"):
            with site.twin.lock:
                cx, cy, cyaw = site.twin.x, site.twin.y, site.twin.yaw
            self._send_json(200, {
                "status": "ok",
                "state": "VERIFIED",
                "ready": True,
                "rgb_bmp_base64": site.rgb_cloud.render_d435_camera_bmp(cx, cy, cyaw),
                "extrinsics": {"tx": 0.082, "ty": -0.011, "tz": 0.145, "rms_mm": 13.1},
                "checks": [{"name": "odom_fresh", "ok": True}, {"name": "clear_corridor", "ok": True}],
            })
            return

        if url.path == "/api/live-sensor-frame":
            sensor = params.get("sensor", ["d435"])[0]
            with site.twin.lock:
                cx, cy, cyaw = site.twin.x, site.twin.y, site.twin.yaw
            if sensor == "rtk":
                self._send_json(200, site._live_rtk_frame(cx, cy))
                return
            snap = site.build_state_snapshot(include_grid=False)
            self._send_json(200, {
                "sensor": sensor,
                "fresh": True,
                "age_s": 0.05,
                "stamp_ns": time.time_ns(),
                "bmp_base64": site.rgb_cloud.render_d435_camera_bmp(cx, cy, cyaw) if sensor == "d435" else None,
                "width": 192,
                "height": 128,
                "cloud": snap["cockpit"]["cloud_3d"][:160],
                "odom": snap["sources"]["odom"]["data"],
                "imu": snap["sources"]["imu"]["data"],
                "rate_hz": 20.0,
                "battery_age_s": 0.5,
                "battery": {"voltage_v": 25.4, "percentage": 89},
            })
            return

        if url.path in ("/records/manifest.json", "/records/review-compare/manifest.json"):
            self._send_json(200, {
                "schema_version": 1,
                "source": "live_las_twin",
                "records": [{"id": "prelaunch-las-live", "label": "真实外场 3.32 亿点 LAS 实时仿真快照", "stamp": utc_now()}],
            })
            return

        if url.path == "/api/interactions":
            self._send_json(200, {"pending": [], "history": []})
            return

        if url.path == "/api/campus-mission/views":
            self._send_json(200, {"recording": "/#review"})
            return

        if not url.path.startswith("/api/"):
            super().do_GET()
            return

        self._send_json(404, {"error": f"unhandled api {url.path}"})


def main():
    default_twin = ROOT / "artifacts/verification/sdd082-outdoor-semantic-nl-20261204/twin_render"
    if not (default_twin / "occ_i8.bin").is_file():
        default_twin = ROOT / "artifacts/verification/prelaunch-field-20261207/orin-baseline/twin_render"
    twin_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else default_twin
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "artifacts/verification/prelaunch-field-20261207/live-acceptance"
    out_dir.mkdir(parents=True, exist_ok=True)

    rgb_cache_path = ROOT / "artifacts/verification/prelaunch-field-20261207/orin-baseline/las_rgb_cloud.bin"
    rgb_cloud = LasRgbPointCloud(rgb_cache_path)
    if rgb_cloud.total_points == 0:
        raise RuntimeError(f"Missing true-color LAS RGB voxel cache at {rgb_cache_path}")

    field = RealLasFieldTwinData(twin_dir)
    grid = extract_las_roi_grid(field, ROI_BOUNDS)
    assert not field.is_occupied(*START_POSE[:2]), "START_POSE occupied in outdoor LAS grid"
    raw_wg = json.loads((twin_dir / "walk_graph.json").read_text(encoding="utf-8")) if (twin_dir / "walk_graph.json").is_file() else {}
    walk_graph = filter_walk_graph_roi(raw_wg, ROI_BOUNDS)

    work = Path(tempfile.mkdtemp(prefix="prelaunch-las-"))
    processes = []
    twin = None
    servers = []
    try:
        # 1. Start 20Hz Outdoor LAS Physics Twin + CoreHttpBridge
        twin = LasPhysicsTwin(field, grid, work / "core.db", START_POSE)
        bridge_srv = CoreBridgeHTTP(("127.0.0.1", 0), twin)
        bridge_port = bridge_srv.server_address[1]
        threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()
        servers.append(bridge_srv)

        # 2. Start Real Survey Providers (in-process + HTTP)
        providers_map = build_provider_endpoints(work / "maps")
        prov_srv = SurveyProviderHTTP(("127.0.0.1", 0), providers_map, ProvidersHTTP)
        prov_port = prov_srv.server_address[1]
        threading.Thread(target=prov_srv.serve_forever, daemon=True).start()
        servers.append(prov_srv)

        rt_dir = work / "runtime"
        tools_dir = work / "tools"
        rt_dir.mkdir(parents=True, exist_ok=True)
        tools_dir.mkdir(parents=True, exist_ok=True)
        for src in (ROOT / "capabilities/hardware-autonomy/runtime").glob("*.json"):
            txt = src.read_text(encoding="utf-8").replace("http://127.0.0.1:8138", f"http://127.0.0.1:{prov_port}")
            (rt_dir / src.name).write_text(txt, encoding="utf-8")

        # Reserve ephemeral ports for Agent & Console cleanly so Agent knows EDGE_RTK_FRAME_URL
        with socket.socket() as s1, socket.socket() as s2:
            s1.bind(("127.0.0.1", 0))
            agent_port = s1.getsockname()[1]
            s2.bind(("127.0.0.1", 0))
            console_port = s2.getsockname()[1]
        agent_url = f"http://127.0.0.1:{agent_port}"
        console_url = f"http://127.0.0.1:{console_port}"

        register_inprocess_endpoints(f"http://127.0.0.1:{prov_port}", providers_map, directory=rt_dir)
        survey = Survey(
            twin,
            {
                "radius": 0.22,
                "clearance_margin_m": 0.04,
                "max_step": 1.25,
                "execution_mode": "continuous_path",
                "observed_prefix": False,
                "max_goals": 40,
                "max_refocus": 2,
                "timeout_s": 120,
                "area": {"aliases": ["外场真实园区", "中心广场区", "林荫主干道区", "北区枢纽区", "连廊建筑区"], "bounds": list(ROI_BOUNDS)},
                "robot_id": "real-las-outdoor-field",
                "calibration_id": "lingao.d435_mid360.20261203",
                "environment": "simulation",
            },
            work / "survey.json",
            rt_dir,
            agent_url,
        )
        publication = build_las_semantic_map(providers_map, survey, grid, "R1", field, walk_graph)
        survey_srv = ThreadingHTTPServer(("127.0.0.1", 0), SurveyHTTP)
        survey_srv.survey = survey
        survey_port = survey_srv.server_address[1]
        survey_url = f"http://127.0.0.1:{survey_port}"
        threading.Thread(target=survey_srv.serve_forever, daemon=True).start()
        servers.append(survey_srv)

        stop_tick = threading.Event()

        def survey_loop():
            while not stop_tick.is_set():
                try:
                    survey.tick()
                except Exception:
                    pass
                time.sleep(0.08)

        threading.Thread(target=survey_loop, daemon=True).start()

        for src in (ROOT / "capabilities/hardware-autonomy/tools").glob("*.json"):
            txt = src.read_text(encoding="utf-8").replace("http://127.0.0.1:8139", survey_url)
            (tools_dir / src.name).write_text(txt, encoding="utf-8")

        # 3. Start Production-Contract Console HTTP Server FIRST so Agent RTK lookup works immediately
        site = ConsoleSiteState(work, twin, rgb_cloud, survey, providers_map, agent_url, survey_url, publication)
        console_srv = PrelaunchConsoleHTTP(("127.0.0.1", console_port), site)
        threading.Thread(target=console_srv.serve_forever, daemon=True).start()
        servers.append(console_srv)
        wait_http(console_url + "/api/state", timeout=10.0)

        # 4. Launch Real Production `agent/service.py` subprocess (zero-rclpy HttpCoreRobot mode)
        agent_env = dict(
            os.environ,
            EDGE_CONTRACT_DIR=str(work / "contracts"),
            EDGE_TASK_DIR=str(work / "tasks"),
            EDGE_AGENT_BIND="127.0.0.1",
            EDGE_AGENT_PORT=str(agent_port),
            EDGE_CONSOLE_PORT=str(console_port),
            EDGE_RTK_FRAME_URL=f"{console_url}/api/live-sensor-frame?sensor=rtk",
            EDGE_PLUGIN_DIR=str(ROOT / "plugins"),
            EDGE_EXTRA_PLUGIN_DIR=str(tools_dir),
            EDGE_SKILL_WORKFLOWS="1",
            EDGE_INSPECT_MAX_COORD_M="150",
            EDGE_CORE_BRIDGE_URL=f"http://127.0.0.1:{bridge_port}",
            PYTHONUTF8="1",
        )
        (work / "contracts").mkdir(exist_ok=True)
        agent_log = (out_dir / "agent.log").open("wb")
        agent_proc = subprocess.Popen(
            [sys.executable, "-E", "-s", "-Bu", str(ROOT / "agent/service.py")],
            env=agent_env,
            cwd=str(ROOT),
            stdout=agent_log,
            stderr=subprocess.STDOUT,
        )
        processes.append(agent_proc)
        wait_http(agent_url + "/agent/skills", timeout=20.0)

        meta = {
            "console_url": console_url,
            "agent_url": agent_url,
            "survey_url": survey_url,
            "bridge_url": f"http://127.0.0.1:{bridge_port}",
            "las_stats": field.meta.get("stats"),
            "las_occ_sha256": hashlib.sha256(field.occ.tobytes()).hexdigest(),
            "las_rgb_voxels": rgb_cloud.total_points,
            "roi_grid": {"width": grid["width"], "height": grid["height"], "resolution": grid["resolution"], "origin": grid["origin"]},
            "outdoor_zones": [z["name"] for z in OUTDOOR_ZONES],
            "map_ref": publication["map_ref"],
            "landmarks": publication["landmarks"],
        }
        (out_dir / "site-endpoints.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print("SITE_READY " + json.dumps({"console_url": console_url, "agent_url": agent_url, "rgb_voxels": rgb_cloud.total_points}), flush=True)

        # 5. Run the Real Edge 158 CDP Full-Matrix Browser Acceptance + Video Frame Capture
        driver = ROOT / "tests/system/prelaunch_field_browser.mjs"
        browser_proc = subprocess.run(
            ["node", str(driver), console_url, str(out_dir)],
            cwd=str(ROOT),
            text=True,
            encoding="utf-8",
            timeout=480,
        )
        stop_tick.set()
        site.sync_agent_events()
        with twin.lock:
            final_summary = {
                "browser_exit_code": browser_proc.returncode,
                "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                "source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in (
                    "tests/system/prelaunch_field_las_site.py", "tests/system/prelaunch_field_browser.mjs",
                    "agent/planning.py", "agent/service.py", "exploration/survey_session.py",
                    "edge_contracts/task_presentation.py", "edge_contracts/scene_graph.py",
                    "plugins/skills/semantic-navigation.skill.json", "console/web/app.js",
                    "console/web/task-result-workbench.js", "console/web/monitor-roam-atlas.js", "console/web/cockpit.js",
                    "console/web/index.html", "console/web/plugin-host.js", "console/web/plugins/manifest.json")},
                "las": {
                    "source_dir": str(twin_dir),
                    "total_las_points": field.meta["stats"]["total_las_points"],
                    "occ_sha256": hashlib.sha256(field.occ.tobytes()).hexdigest(),
                    "rgb_voxels_loaded": rgb_cloud.total_points,
                    "roi_bounds": list(ROI_BOUNDS),
                    "roi_shape": [grid["width"], grid["height"]],
                    "resolution_m": grid["resolution"],
                    "zones": [z["name"] for z in OUTDOOR_ZONES],
                    "facility_count": len(WORLD_STATIC_FACILITIES),
                },
                "final_pose": [round(twin.x, 4), round(twin.y, 4), round(twin.yaw, 4)],
                "contacts": twin.contacts,
                "motion_count": twin.motion_count,
                "missions": list(twin.missions.values()),
                "trajectory_points": len(twin.trajectory),
                "trajectory": twin.trajectory[-500:],
            }
        (out_dir / "site-summary.json").write_text(json.dumps(final_summary, ensure_ascii=False, indent=2), encoding="utf-8")
        sys.exit(browser_proc.returncode)
    finally:
        for srv in reversed(servers):
            try:
                srv.shutdown()
            except Exception:
                pass
        if twin is not None:
            twin.close()
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    main()
