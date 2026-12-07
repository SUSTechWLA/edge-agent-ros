#!/usr/bin/env python3
"""SDD-075 End-to-End 3-Stage ROS 2 + C++20 Simulation Acceptance Suite.

Validates the complete real-robot field pipeline inside an isolated ROS 2 Jazzy container
running real C++20 `edge_core_node` + `edge_gateway_node` + `edge_adapter_wheeled` +
`slam_gnss_bridge` + `survey_providers` + `survey_service` + `agent`:
  Stage 1: Indoor sensor extrinsic + GNSS lever-arm calibration (`active_calibration.json`)
  Stage 2: Manual FAST-LIVO2 + GPS indoor/outdoor HD map collection, drift rectification & publication
  Stage 3A: Barren open-field cold-boot auto-relocalization (~1.05m safe micro-move) + multi-stop
            outdoor->indoor autonomous navigation under 3.2% drift, 4.8m multipath spike & 2.4m LIVO jump
  Stage 3B: Indoor NO_FIX cold-boot 0.00m FAST-LIVO2 structural relocalization + indoor->outdoor navigation
  Stage 3C: Zero-motion safety block in NO_FIX featureless open field (0.0000m displacement)
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import NamedTuple
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts.calibration_registry import (
    build_active_calibration_record,
    validate_active_calibration_record,
    write_active_calibration,
)
from edge_contracts.gnss_enu import SE2Transform, enu_to_lla, format_gngga, wrap_angle
from perception.manual_hd_map import (
    build_manual_hd_publication_payload,
    publish_hd_map_to_services,
)

ORIGIN_LLA = (31.280000, 121.500000, 5.0)
LEVER_ARM_M = (-0.08, 0.0, 0.32)

# World geometry: Indoor lobby x in [-11..0], y in [-4.2..+4.2], doorway at x=0, y in [-1.6..+1.6],
# plus asymmetric indoor column at (-6.8.. -5.4, +2.0..+3.2); barren open outdoor field x in [0..60]!
WORLD_WALLS: list[tuple[float, float, float, float]] = [
    (-11.0, -4.2, -11.0, 4.2),   # Indoor west wall
    (-11.0, -4.2, 0.0, -4.2),    # Indoor south wall
    (-11.0, 4.2, 0.0, 4.2),      # Indoor north wall
    (0.0, -4.2, 0.0, -1.6),      # East facade south of doorway
    (0.0, 1.6, 0.0, 4.2),        # East facade north of doorway
    (-6.8, 2.0, -5.4, 2.0),      # Asymmetric indoor structural pillar
    (-6.8, 2.0, -6.8, 3.2),
]


def _http_json(method: str, url: str, body: dict | None = None, timeout_s: float = 10.0) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read(8 * 1024 * 1024))


def _wait_http(url: str, timeout_s: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last_err = None
    while time.monotonic() < deadline:
        try:
            return _http_json("GET", url, timeout_s=2.0)
        except Exception as exc:
            last_err = exc
            time.sleep(0.25)
    raise RuntimeError(f"HTTP service {url} did not become ready: {last_err}")


def _raycast_world_scan(
    rx: float,
    ry: float,
    ryaw: float,
    walls: list[tuple[float, float, float, float]],
    *,
    num_bins: int = 360,
    range_max: float = 16.0,
) -> list[float]:
    sx = rx + 0.08 * math.cos(ryaw)
    sy = ry + 0.08 * math.sin(ryaw)
    if sx > range_max + 0.2 and all(max(x1, x2) <= 0.1 for x1, _, x2, _ in walls):
        return [range_max] * num_bins
    angle_min = -math.pi
    inc = (2.0 * math.pi) / num_bins
    out: list[float] = []
    for i in range(num_bins):
        ang = ryaw + angle_min + i * inc
        dx, dy = math.cos(ang), math.sin(ang)
        best = range_max
        for x1, y1, x2, y2 in walls:
            seg_x, seg_y = x2 - x1, y2 - y1
            denom = dx * seg_y - dy * seg_x
            if abs(denom) < 1e-9:
                continue
            t = ((x1 - sx) * seg_y - (y1 - sy) * seg_x) / denom
            u = ((x1 - sx) * dy - (y1 - sy) * dx) / denom
            if 0.08 <= t < best and 0.0 <= u <= 1.0:
                best = t
        out.append(best)
    return out


def _write_ascii_pcd(path: Path, points_xyzrgb: list[tuple[float, float, float, int, int, int]]) -> None:
    lines = [
        "# .PCD v0.7",
        "VERSION 0.7",
        "FIELDS x y z rgb",
        "SIZE 4 4 4 4",
        "TYPE F F F U",
        "COUNT 1 1 1 1",
        f"WIDTH {len(points_xyzrgb)}",
        "HEIGHT 1",
        "VIEWPOINT 0 0 0 1 0 0 0",
        f"POINTS {len(points_xyzrgb)}",
        "DATA ascii",
    ]
    for x, y, z, r, g, b in points_xyzrgb:
        rgb_u32 = ((int(r) & 0xFF) << 16) | ((int(g) & 0xFF) << 8) | (int(b) & 0xFF)
        lines.append(f"{x:.4f} {y:.4f} {z:.4f} {rgb_u32}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _simulate_stage2_manual_collection(out_dir: Path, cal_path: Path) -> dict:
    """Simulate Stage 2 manual operator teleop collecting FAST-LIVO2 cloud + drifted trajectory + GPS."""
    drift_yaw = 0.036
    drift_scale = 1.030

    def to_drifted_livo(mx: float, my: float, myaw: float) -> tuple[float, float, float]:
        # Structured indoor lobby (mx <= 0) has rigid LIVO geometry; barren outdoor field (mx > 0) accumulates 3.0% scale drift
        eff_x = mx * drift_scale if mx > 0.0 else mx
        eff_y = my * (drift_scale if mx > 0.0 else 1.0)
        lx = eff_x * math.cos(drift_yaw) - eff_y * math.sin(drift_yaw)
        ly = eff_x * math.sin(drift_yaw) + eff_y * math.cos(drift_yaw)
        return lx, ly, wrap_angle(myaw + drift_yaw)

    route_pts = [
        (-8.5, 0.0),
        (0.0, 0.0),
        (14.0, 0.0),
        (20.0, -6.0),
        (13.0, 6.5),
        (0.0, 0.0),
        (-6.8, 0.0),
    ]
    traj: list[dict] = []
    gnss: list[dict] = []
    cloud: list[tuple[float, float, float, int, int, int]] = []
    rng = random.Random(20261203)
    ts = 1000.0
    for (ax, ay), (bx, by) in zip(route_pts, route_pts[1:]):
        dist = math.hypot(bx - ax, by - ay)
        yaw = math.atan2(by - ay, bx - ax)
        steps = max(4, int(math.ceil(dist / 1.4)))
        for k in range(steps):
            frac = k / steps
            mx = ax + (bx - ax) * frac
            my = ay + (by - ay) * frac
            lx, ly, lyaw = to_drifted_livo(mx, my, yaw)
            ts += 0.4
            traj.append({"stamp_s": ts, "x": lx, "y": ly, "z": 0.0, "yaw": lyaw})
            for lat_off in (-1.4, -0.7, 0.0, 0.7, 1.4):
                px = lx - math.sin(lyaw) * lat_off
                py = ly + math.cos(lyaw) * lat_off
                cloud.append((px, py, 0.0, 128, 132, 136))
            # Outdoor GNSS reception (NO_FIX indoors when mx < -0.5)
            if mx >= 0.5:
                fix_q = 4 if mx > 3.5 else 5
                std_m = 0.018 if fix_q == 4 else 0.18
                ant_e = mx + math.cos(yaw) * LEVER_ARM_M[0] + rng.gauss(0.0, std_m)
                ant_n = my + math.sin(yaw) * LEVER_ARM_M[0] + rng.gauss(0.0, std_m)
                lat, lon, alt = enu_to_lla(ant_e, ant_n, ORIGIN_LLA[2], ORIGIN_LLA)
                gnss.append({
                    "stamp_s": ts,
                    "latitude": lat,
                    "longitude": lon,
                    "altitude": alt,
                    "fix_quality": fix_q,
                    "satellites": 21 if fix_q == 4 else 13,
                    "hdop": 0.68 if fix_q == 4 else 1.25,
                })

    # Add 3D FAST-LIVO2 wall points in drifted LIVO frame
    for x1, y1, x2, y2 in WORLD_WALLS:
        seg_len = math.hypot(x2 - x1, y2 - y1)
        steps = max(5, int(math.ceil(seg_len / 0.10)))
        for k in range(steps + 1):
            wx = x1 + (x2 - x1) * (k / steps)
            wy = y1 + (y2 - y1) * (k / steps)
            lx, ly, _ = to_drifted_livo(wx, wy, 0.0)
            cloud.append((lx, ly, 0.95, 185, 185, 190))

    pcd_path = out_dir / "stage2_fastlivo2_cloud.pcd"
    _write_ascii_pcd(pcd_path, cloud)
    return build_manual_hd_publication_payload(
        poses_odom=traj,
        gnss_samples=gnss,
        calibration_record_or_path=cal_path,
        pcd_or_ply_path=pcd_path,
        source_sensor="front_mid360",
        waypoints=[
            {
                "entity_id": "outdoor.north_station",
                "name": "北侧外场观测站",
                "aliases": ["北侧观测站"],
                "environment": "outdoor",
                "zone": "open_field",
                "map_xy": [13.0, 6.5],
            },
            {
                "entity_id": "outdoor.east_base",
                "name": "东侧外场基站",
                "aliases": ["东侧基站"],
                "environment": "outdoor",
                "zone": "open_field",
                "map_xy": [14.0, 0.0],
            },
            {
                "entity_id": "indoor.lobby_standby",
                "name": "室内门厅待命点",
                "aliases": ["门厅待命点", "室内待命点"],
                "environment": "indoor",
                "zone": "indoor_lobby",
                "map_xy": [-6.8, 0.0],
            },
        ],
        origin_lla=ORIGIN_LLA,
        map_id="sdd075-field-hd-map",
        corridor_half_width_m=2.10,
    )


class LinuxProcess(NamedTuple):
    pid: int
    ppid: int
    session: int
    start: int
    ticks: int
    rss_bytes: int
    state: str

    @property
    def identity(self):
        return (self.pid, self.start)


def _process_stat(pid: int) -> LinuxProcess:
    # comm may contain spaces and parentheses. Read identity, CPU and RSS together.
    raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    f = raw[raw.rindex(")") + 2:].split()
    return LinuxProcess(pid, int(f[1]), int(f[3]), int(f[19]), int(f[11]) + int(f[12]),
                        int(f[21]) * os.sysconf("SC_PAGE_SIZE"), f[0])


class ServiceResourceSampler:
    def __init__(self):
        self.roots = {}
        self.expected_services = set()
        self.previous = {}
        self.last_time = None
        self.clock_ticks = os.sysconf("SC_CLK_TCK")
        self.lock = threading.Lock()
        self.processes = {}
        self.peak_by_service = {}
        self.peak_sum = 0
        self.elapsed = self.cpu_seconds = self.peak_cpu = 0.0
        self.cpu_windows = 0

    def register(self, name, process):
        with self.lock:
            root = _process_stat(process.pid)
            if root.session != root.pid:
                raise ValueError("each measured service needs its own process session")
            self.roots[root.identity] = name
            self.expected_services.add(name)

    def sample(self):
        with self.lock:
            rows = {}
            for entry in Path("/proc").iterdir():
                if entry.name.isdecimal():
                    try:
                        row = _process_stat(int(entry.name))
                    except (FileNotFoundError, ProcessLookupError):
                        continue
                    if row.state not in ("Z", "X"):
                        rows[row.pid] = row
            return self._account(rows, time.monotonic())

    def _account(self, rows, now):
        # A session keeps ownership when a launcher exits. Previously observed
        # descendants that switched sessions also keep their original owner.
        sessions = {pid: name for (pid, start), name in self.roots.items()
                    if pid not in rows or rows[pid].start == start}
        members = {}
        children = defaultdict(list)
        for pid, row in rows.items():
            children[row.ppid].append(pid)
            owner = sessions.get(row.session)
            if owner is None and row.identity in self.previous:
                owner = self.previous[row.identity][0]
            if owner is not None:
                members[pid] = owner
        pending = list(members)
        while pending:
            pid = pending.pop()
            for child in children[pid]:
                if child not in members:
                    members[child] = members[pid]
                    pending.append(child)

        active_sessions = {rows[p].session for p in members}
        self.roots = {identity: name for identity, name in self.roots.items()
                      if identity[0] in active_sessions and
                      (identity[0] not in rows or rows[identity[0]].start == identity[1])}
        rss_by_service = defaultdict(int)
        current = {}
        delta_ticks = 0
        for pid, name in members.items():
            row = rows[pid]
            rss_by_service[name] += row.rss_bytes
            previous = self.previous.get(row.identity)
            delta = row.ticks - previous[1] if previous else 0
            delta_ticks += delta
            current[row.identity] = (name, row.ticks)
            if row.identity not in self.processes:
                self.processes[row.identity] = {"service": name, "pid": pid, "start_ticks": row.start,
                                                "exe": None, "peak_rss_mib": 0.0, "sampled_cpu_ticks": 0}
            observed = self.processes[row.identity]
            if observed["exe"] is None:
                try:
                    exe = Path(os.readlink(f"/proc/{pid}/exe")).name
                    if _process_stat(pid).identity == row.identity:
                        observed["exe"] = exe
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    pass
            observed["peak_rss_mib"] = max(observed["peak_rss_mib"], row.rss_bytes / 2**20)
            observed["sampled_cpu_ticks"] += delta
        self.peak_sum = max(self.peak_sum, sum(rss_by_service.values()))
        for name, rss in rss_by_service.items():
            self.peak_by_service[name] = max(self.peak_by_service.get(name, 0), rss)
        if self.last_time is not None and self.previous:
            elapsed = now - self.last_time
            if elapsed > 0:
                cpu = delta_ticks / self.clock_ticks
                self.peak_cpu = max(self.peak_cpu, cpu / elapsed)
                self.cpu_seconds += cpu
                self.elapsed += elapsed
                self.cpu_windows += 1
        self.previous, self.last_time = current, now
        return rss_by_service

    def report(self):
        return {"per_service_peak_rss_mb": {k: round(v / 2**20, 2) for k, v in self.peak_by_service.items()},
                "total_services_peak_rss_mb": round(self.peak_sum / 2**20, 2),
                "mean_services_cpu_cores": round(self.cpu_seconds / self.elapsed, 3) if self.elapsed else None,
                "peak_services_cpu_cores": round(self.peak_cpu, 3) if self.cpu_windows else None,
                "sample_interval_count": self.cpu_windows, "processes": list(self.processes.values())}


def _container_budget():
    # Docker's private cgroup namespace may expose the process group as /.
    # A matching cgroup.procs prevents accidentally reporting the host root.
    proc_groups = {}
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        _, controllers, path = line.split(":", 2)
        for controller in controllers.split(","):
            proc_groups[controller] = path
    root = Path("/sys/fs/cgroup")

    def group(controller):
        base = root / controller
        relative = Path(proc_groups[controller].lstrip("/"))
        for location in (base / relative, base):
            if not location.resolve().is_relative_to(base.resolve()):
                continue
            member_file = location / "cgroup.procs"
            if member_file.is_file() and str(os.getpid()) in member_file.read_text().split():
                return location
        raise RuntimeError(f"current process cgroup unavailable for {controller!r}")

    def limit(raw):
        if raw == "max" or int(raw) < 0 or int(raw) >= 2**60:
            return None
        return int(raw)

    if "" in proc_groups:
        cg = group("")
        files = {k: cg / k for k in ("cpu.max", "memory.max", "memory.swap.max", "pids.max")}
        raw = {k: path.read_text().strip() for k, path in files.items()}
        quota, period = raw["cpu.max"].split()
        memory, swap = limit(raw["memory.max"]), limit(raw["memory.swap.max"])
        usage = cg / "memory.current"
        version = 2
    else:
        cpu, mem, pids = group("cpu"), group("memory"), group("pids")
        files = {k: cpu / k for k in ("cpu.cfs_quota_us", "cpu.cfs_period_us")}
        files.update({k: mem / k for k in ("memory.limit_in_bytes", "memory.memsw.limit_in_bytes")})
        files["pids.max"] = pids / "pids.max"
        raw = {k: path.read_text().strip() for k, path in files.items()}
        quota, period = raw["cpu.cfs_quota_us"], raw["cpu.cfs_period_us"]
        memory, memswap = limit(raw["memory.limit_in_bytes"]), limit(raw["memory.memsw.limit_in_bytes"])
        swap = memswap - memory if memory is not None and memswap is not None else None
        usage = mem / "memory.usage_in_bytes"
        version = 1
    quota = limit(quota)
    return {"architecture": os.uname().machine, "cgroup_version": version, "cgroup_raw_limits": raw,
            "docker_cpu_limit_cores": quota / int(period) if quota is not None else None,
            "docker_mem_limit_mb": memory / 2**20 if memory is not None else None,
            "docker_swap_limit_mb": swap / 2**20 if swap is not None else None,
            "docker_pids_limit": limit(raw["pids.max"])}, usage


def _require_orin_budget(report):
    required = {"docker_cpu_limit_cores": 3.5, "docker_mem_limit_mb": 2048.0,
                "docker_swap_limit_mb": 0.0, "docker_pids_limit": 512}
    if any(report.get(k) != v for k, v in required.items()):
        raise RuntimeError(f"SDD-075 AC-4 cgroup budget mismatch: expected {required}, observed {report}")


def run_simulation(artifact_dir: Path) -> dict:
    import array
    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import OccupancyGrid, Odometry
    from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
    from rclpy.executors import MultiThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String

    budget, container_memory = _container_budget()
    _require_orin_budget(budget)
    sampler = ServiceResourceSampler()
    artifact_dir.mkdir(parents=True, exist_ok=True)
    for old_log in artifact_dir.glob("*.log"):
        old_log.unlink(missing_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sdd075-e2e-"))
    procs: list[subprocess.Popen] = []

    class TopicRateStats:
        def __init__(self, max_gap_ignore_s: float = 0.85):
            self.max_gap_ignore_s = max_gap_ignore_s
            self.last_t: float | None = None
            self.dts: list[float] = []
            self.count = 0

        def mark(self) -> None:
            now = time.monotonic()
            self.count += 1
            if self.last_t is not None:
                dt = now - self.last_t
                if 0.0 <= dt <= self.max_gap_ignore_s:
                    self.dts.append(dt)
            self.last_t = now

        def summary(self) -> dict:
            if not self.dts:
                return {"samples": self.count, "mean_hz": 0.0, "p50_dt_ms": 0.0, "p95_dt_ms": 0.0, "max_dt_ms": 0.0}
            s_dts = sorted(self.dts)
            mean_dt = sum(s_dts) / len(s_dts)
            p50 = s_dts[len(s_dts) // 2]
            p95 = s_dts[min(len(s_dts) - 1, int(0.95 * len(s_dts)))]
            return {
                "samples": self.count,
                "mean_hz": round(1.0 / max(1e-6, mean_dt), 2),
                "p50_dt_ms": round(p50 * 1000.0, 2),
                "p95_dt_ms": round(p95 * 1000.0, 2),
                "max_dt_ms": round(s_dts[-1] * 1000.0, 2),
            }

    class FieldPhysicsTwin(Node):
        """50 Hz kinematic ground-truth + drifted open-field FAST-LIVO2 + indoor/outdoor GNSS simulator."""

        def __init__(self):
            super().__init__("sdd075_field_physics_twin")
            self.lock = threading.Lock()
            self.rng = random.Random(75075)
            self.reset_cold_boot(true_x=18.5, true_y=-5.5, true_yaw=2.35, drift_scale=1.032, drift_yaw_per_m=0.0035)

            self.jam_gnss = False
            self.inject_multipath_next = False
            self.inject_livo_jump_offset = 0.0
            self.latest_loc_status: dict | None = None
            self.multipath_injected_count = 0
            self.livo_jump_injected_count = 0
            self.rate_pose = TopicRateStats(max_gap_ignore_s=0.40)
            self.rate_scan = TopicRateStats(max_gap_ignore_s=0.50)
            self.rate_grid = TopicRateStats(max_gap_ignore_s=0.80)
            self.rate_loc = TopicRateStats(max_gap_ignore_s=0.80)
            self.rate_cmd = TopicRateStats(max_gap_ignore_s=0.35)

            self.pub_wheel_odom = self.create_publisher(Odometry, "/lingao/odom", qos_profile_sensor_data)
            self.pub_livo_odom = self.create_publisher(Odometry, "/aft_mapped_to_init", qos_profile_sensor_data)
            self.pub_scan = self.create_publisher(LaserScan, "/scan", qos_profile_sensor_data)
            self.pub_rtk = self.create_publisher(String, "/rtk/gngga", 10)
            map_qos = QoSProfile(
                depth=1,
                reliability=ReliabilityPolicy.RELIABLE,
                durability=DurabilityPolicy.TRANSIENT_LOCAL,
            )
            self.pub_grid = self.create_publisher(OccupancyGrid, "/edge/perception/map", map_qos)

            self.fast_pose_cb_group = MutuallyExclusiveCallbackGroup()
            self.rx_pose_cb_group = MutuallyExclusiveCallbackGroup()
            self.sensor_cb_group = MutuallyExclusiveCallbackGroup()
            self.last_step_mono = time.monotonic()
            self._wall_pts_xy: list[tuple[float, float]] = []
            for x1, y1, x2, y2 in WORLD_WALLS:
                steps = max(2, int(math.ceil(math.hypot(x2 - x1, y2 - y1) / 0.14)))
                for k in range(steps + 1):
                    self._wall_pts_xy.append((x1 + (x2 - x1) * (k / steps), y1 + (y2 - y1) * (k / steps)))
            self._zero_grid = array.array("b", [0]) * (120 * 120)

            repub_qos = QoSProfile(depth=25, reliability=ReliabilityPolicy.RELIABLE)
            self.create_subscription(Twist, "/cmd_vel", self._on_cmd_vel, 10, callback_group=self.fast_pose_cb_group)
            self.create_subscription(String, "/edge/localization/status", self._on_loc_status, 10, callback_group=self.rx_pose_cb_group)
            self.create_subscription(Odometry, "/edge/perception/pose", self._on_repub_pose, repub_qos, callback_group=self.rx_pose_cb_group)

            self.create_timer(0.10, self._publish_scan, callback_group=self.sensor_cb_group)      # 10 Hz 360-deg LaserScan
            self.create_timer(0.20, self._publish_grid, callback_group=self.sensor_cb_group)      # 5 Hz rolling 24x24m odom grid
            self.create_timer(0.20, self._publish_gnss, callback_group=self.sensor_cb_group)      # 5 Hz indoor/outdoor GNSS

        def reset_rates(self) -> None:
            with self.lock:
                self.rate_pose = TopicRateStats(max_gap_ignore_s=0.40)
                self.rate_scan = TopicRateStats(max_gap_ignore_s=0.50)
                self.rate_grid = TopicRateStats(max_gap_ignore_s=0.80)
                self.rate_loc = TopicRateStats(max_gap_ignore_s=0.80)
                self.rate_cmd = TopicRateStats(max_gap_ignore_s=0.35)

        def reset_cold_boot(
            self,
            *,
            true_x: float,
            true_y: float,
            true_yaw: float,
            drift_scale: float = 1.032,
            drift_yaw_per_m: float = 0.0035,
        ) -> None:
            with self.lock:
                self.true_x = float(true_x)
                self.true_y = float(true_y)
                self.true_yaw = wrap_angle(float(true_yaw))
                self.odom_x = 0.0
                self.odom_y = 0.0
                self.odom_yaw = 0.0
                self.cmd_v = 0.0
                self.cmd_w = 0.0
                self.cmd_mono = 0.0
                self.drift_scale = float(drift_scale)
                self.drift_yaw_per_m = float(drift_yaw_per_m)
                self.true_distance_m = 0.0
                self.max_displacement_from_boot_m = 0.0
                self.boot_true_xy = (float(true_x), float(true_y))
                self.world_trail: list[list[float]] = [[round(true_x, 4), round(true_y, 4)]]

        def _on_cmd_vel(self, msg: Twist) -> None:
            with self.lock:
                self.cmd_v = max(-1.2, min(1.2, float(msg.linear.x)))
                self.cmd_w = max(-2.2, min(2.2, float(msg.angular.z)))
                self.cmd_mono = time.monotonic()
                if abs(self.cmd_v) > 0.01 or abs(self.cmd_w) > 0.02:
                    self.rate_cmd.mark()

        def _on_repub_pose(self, _msg: Odometry) -> None:
            with self.lock:
                self.rate_pose.mark()

        def _on_loc_status(self, msg: String) -> None:
            try:
                data = json.loads(msg.data)
                if isinstance(data, dict):
                    with self.lock:
                        self.latest_loc_status = data
                        self.rate_loc.mark()
            except ValueError:
                pass

        @staticmethod
        def _fill_quat(ori, yaw: float) -> None:
            ori.x = 0.0
            ori.y = 0.0
            ori.z = math.sin(0.5 * yaw)
            ori.w = math.cos(0.5 * yaw)

        def _step_physics(self) -> None:
            now_mono = time.monotonic()
            dt = min(0.05, max(0.004, now_mono - self.last_step_mono))
            self.last_step_mono = now_mono
            stamp = self.get_clock().now().to_msg()
            with self.lock:
                if now_mono - self.cmd_mono > 0.35:
                    v, w = 0.0, 0.0
                else:
                    v, w = self.cmd_v, self.cmd_w

                ds = v * dt
                dyaw = w * dt
                mid_true_yaw = self.true_yaw + 0.5 * dyaw
                self.true_x += ds * math.cos(mid_true_yaw)
                self.true_y += ds * math.sin(mid_true_yaw)
                self.true_yaw = wrap_angle(self.true_yaw + dyaw)
                self.true_distance_m += abs(ds)
                disp = math.hypot(self.true_x - self.boot_true_xy[0], self.true_y - self.boot_true_xy[1])
                if disp > self.max_displacement_from_boot_m:
                    self.max_displacement_from_boot_m = disp
                if math.hypot(self.true_x - self.world_trail[-1][0], self.true_y - self.world_trail[-1][1]) >= 0.05:
                    self.world_trail.append([round(self.true_x, 4), round(self.true_y, 4)])

                # In barren open field (true_x > 6m), local odometry drifts in scale and heading!
                in_barren = self.true_x > 6.0
                ds_odom = ds * (self.drift_scale if in_barren else 1.002)
                dyaw_odom = dyaw + (abs(ds) * self.drift_yaw_per_m if in_barren else 0.0)
                mid_odom_yaw = self.odom_yaw + 0.5 * dyaw_odom
                self.odom_x += ds_odom * math.cos(mid_odom_yaw)
                self.odom_y += ds_odom * math.sin(mid_odom_yaw)
                self.odom_yaw = wrap_angle(self.odom_yaw + dyaw_odom)

                ox, oy, oyaw = self.odom_x, self.odom_y, self.odom_yaw
                livo_jump = self.inject_livo_jump_offset

            for pub, frame_id, child_id, px, py, pyaw in (
                (self.pub_wheel_odom, "odom", "base_foot", ox, oy, oyaw),
                (self.pub_livo_odom, "camera_init", "aft_mapped", ox + livo_jump, oy - 0.4 * livo_jump, oyaw),
            ):
                m = Odometry()
                m.header.stamp = stamp
                m.header.frame_id = frame_id
                m.child_frame_id = child_id
                m.pose.pose.position.x = px
                m.pose.pose.position.y = py
                self._fill_quat(m.pose.pose.orientation, pyaw)
                m.twist.twist.linear.x = v
                m.twist.twist.angular.z = w
                pub.publish(m)

        def _publish_scan(self) -> None:
            with self.lock:
                tx, ty, tyaw = self.true_x, self.true_y, self.true_yaw
            ranges = _raycast_world_scan(tx, ty, tyaw, WORLD_WALLS, num_bins=360, range_max=16.0)
            msg = LaserScan()
            msg.header.stamp = self.get_clock().now().to_msg()
            msg.header.frame_id = "laser_link"
            msg.angle_min = -math.pi
            msg.angle_max = math.pi - (2.0 * math.pi / 360.0)
            msg.angle_increment = (2.0 * math.pi) / 360.0
            msg.range_min = 0.10
            msg.range_max = 16.0
            msg.ranges = ranges
            self.pub_scan.publish(msg)
            with self.lock:
                self.rate_scan.mark()

        def _publish_grid(self) -> None:
            with self.lock:
                tx, ty, tyaw = self.true_x, self.true_y, self.true_yaw
                ox, oy, oyaw = self.odom_x, self.odom_y, self.odom_yaw
            res = 0.20
            w = h = 120  # 24m x 24m rolling window in odom
            gox = round(ox - 12.0, 2)
            goy = round(oy - 12.0, 2)
            cells = array.array("b", self._zero_grid)
            if tx <= 15.6:
                dyaw_wo = wrap_angle(oyaw - tyaw)
                cd, sd = math.cos(dyaw_wo), math.sin(dyaw_wo)
                inv_res = 1.0 / res
                for wx, wy in self._wall_pts_xy:
                    rx_rel, ry_rel = wx - tx, wy - ty
                    if rx_rel * rx_rel + ry_rel * ry_rel > 240.25:
                        continue
                    px_o = ox + cd * rx_rel - sd * ry_rel
                    py_o = oy + sd * rx_rel + cd * ry_rel
                    cx = int((px_o - gox) * inv_res)
                    cy = int((py_o - goy) * inv_res)
                    if 0 <= cx < w and 0 <= cy < h:
                        cells[cy * w + cx] = 100

            grid = OccupancyGrid()
            grid.header.stamp = self.get_clock().now().to_msg()
            grid.header.frame_id = "odom"
            grid.info.resolution = res
            grid.info.width = w
            grid.info.height = h
            grid.info.origin.position.x = gox
            grid.info.origin.position.y = goy
            grid.info.origin.orientation.w = 1.0
            grid.data = cells
            self.pub_grid.publish(grid)
            with self.lock:
                self.rate_grid.mark()

        def _publish_gnss(self) -> None:
            with self.lock:
                tx, ty, tyaw = self.true_x, self.true_y, self.true_yaw
                jammed = self.jam_gnss
                do_spike = self.inject_multipath_next
                if do_spike:
                    self.inject_multipath_next = False
                    self.multipath_injected_count += 1

            if jammed or tx < -0.6:
                gga = format_gngga(0.0, 0.0, 0.0, fix_quality=0, satellites=0, hdop=99.9)
                payload = {"gngga": gga}
            else:
                fix_q = 4 if tx > 3.5 else 5
                noise_std = 0.018 if fix_q == 4 else 0.16
                ant_e = tx + math.cos(tyaw) * LEVER_ARM_M[0] + self.rng.gauss(0.0, noise_std)
                ant_n = ty + math.sin(tyaw) * LEVER_ARM_M[0] + self.rng.gauss(0.0, noise_std)
                if do_spike:
                    ant_e += 4.80
                    ant_n -= 2.40
                lat, lon, alt = enu_to_lla(ant_e, ant_n, ORIGIN_LLA[2], ORIGIN_LLA)
                gga = format_gngga(
                    lat, lon, alt,
                    fix_quality=fix_q,
                    satellites=20 if fix_q == 4 else 12,
                    hdop=0.70 if fix_q == 4 else 1.30,
                )
                payload = {"gngga": gga, "lla": [round(lat, 7), round(lon, 7), round(alt, 3)]}

            msg = String()
            msg.data = json.dumps(payload, separators=(",", ":"))
            self.pub_rtk.publish(msg)

    def spawn_proc(name: str, cmd: list[str], extra_env: dict[str, str] | None = None) -> subprocess.Popen:
        env = dict(os.environ)
        env["PYTHONPATH"] = f"{ROOT}:{ROOT / 'agent'}:{env.get('PYTHONPATH', '')}"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if extra_env:
            env.update(extra_env)
        log_path = artifact_dir / f"{name}.log"
        log_f = log_path.open("a", encoding="utf-8")
        p = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log_f, stderr=subprocess.STDOUT,
                             start_new_session=True)
        procs.append(p)
        sampler.register("slam_gnss_bridge" if name.startswith("slam_gnss_bridge") else name, p)
        return p

    res_stop = threading.Event()
    memory_peak_mib = 0.0
    monitor_errors = []

    def _monitor_orin_nx_resources() -> None:
        nonlocal memory_peak_mib
        try:
            while not res_stop.wait(1.5):
                sampler.sample()
                memory_peak_mib = max(memory_peak_mib, int(container_memory.read_text()) / 2**20)
        except Exception as exc:
            monitor_errors.append(repr(exc))

    res_thread = threading.Thread(target=_monitor_orin_nx_resources, daemon=True)
    res_thread.start()

    rclpy.init()
    twin = FieldPhysicsTwin()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(twin)
    spin_thread = threading.Thread(target=executor.spin, daemon=True)
    spin_thread.start()

    def _run_50hz_physics_clock() -> None:
        next_t = time.monotonic()
        while not res_stop.is_set():
            twin._step_physics()
            next_t += 0.02
            now_t = time.monotonic()
            if next_t > now_t:
                time.sleep(next_t - now_t)
            elif now_t - next_t > 0.10:
                next_t = now_t

    phys_thread = threading.Thread(target=_run_50hz_physics_clock, daemon=True)
    phys_thread.start()

    try:
        # =====================================================================
        # STAGE 1: Indoor Sensor Extrinsics + GNSS Antenna Lever-Arm Calibration
        # =====================================================================
        cal_dir = work / "calibration"
        cal_record = build_active_calibration_record(
            calibration_revision="cal.sdd075.stage1",
            robot_id="lingao-orin-nx",
            environment="hardware",
            transforms={
                "front_mid360": {
                    "parent_frame": "camera_color_optical_frame",
                    "child_frame": "front_mid360",
                    "translation_m": [0.08, 0.0, 0.08],
                    "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "holdout_rms_mm": 3.4,
                },
            },
            camera_intrinsics={
                "width": 640, "height": 480,
                "fx": 605.2, "fy": 605.0, "cx": 320.5, "cy": 240.2,
                "distortion_model": "plumb_bob", "d": [0.0, 0.0, 0.0, 0.0, 0.0],
            },
            gnss_extrinsics={
                "sensor_id": "gnss_primary",
                "parent_frame": "base_foot",
                "lever_arm_m": list(LEVER_ARM_M),
                "lever_arm_std_m": 0.012,
                "dual_antenna": False,
            },
            published_at_unix=1_733_200_000.0,
            verified=True,
        )
        cal_path = write_active_calibration(cal_dir / "active_calibration.json", cal_record)
        validated_cal = validate_active_calibration_record(json.loads(cal_path.read_text(encoding="utf-8")))

        # Prepare runtime & plugin directories
        plugins_dir = work / "plugins"
        (plugins_dir / "runtime").mkdir(parents=True)
        shutil.copytree(ROOT / "plugins" / "skills", plugins_dir / "skills")
        for f in (ROOT / "plugins").glob("*.json"):
            shutil.copy2(f, plugins_dir / f.name)
        for f in (ROOT / "capabilities" / "hardware-autonomy" / "runtime").glob("sdd*.json"):
            shutil.copy2(f, plugins_dir / "runtime" / f.name)

        site_yaml = work / "hardware-site.yaml"
        shutil.copy2(ROOT / "capabilities" / "hardware-autonomy" / "hardware-site.yaml", site_yaml)

        site_cfg_path = work / "site-sim.json"
        site_cfg_path.write_text(json.dumps({
            "robot_id": "lingao-orin-nx",
            "calibration_id": "cal.sdd075.stage1",
            "radius": 0.28,
            "clearance_margin_m": 0.16,
            "max_step": 1.35,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
            "allow_live_window": True,
            "corridor_graph": True,
            "require_global_alignment": True,
            "auto_relocalize_on_boot": True,
            "reloc_bootstrap_dist_m": 1.05,
            "locomotion_profile": "lingao_wheeled",
            "max_goals": 65,
            "max_refocus": 1,
            "timeout_s": 420,
            "navigation_map_id": "sdd075-field-hd-map",
            "enu_origin": list(ORIGIN_LLA),
            "max_gnss_snap_m": 15.0,
            "area": {
                "aliases": ["外场测试区", "当前试验区"],
                "bounds": [-20.0, -25.0, 55.0, 25.0],
            },
            "annotations": [],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        maps_dir = work / "survey-maps"
        maps_dir.mkdir()
        task_dir = work / "tasks"
        task_dir.mkdir()
        core_db = work / "edge_core.db"

        # Launch C++20 edge_core_node, C++20 edge_gateway_node, edge_adapter_wheeled, survey_providers, survey_service, agent
        spawn_proc("edge_core", [
            "ros2", "run", "edge_core", "edge_core_node",
            "--ros-args",
            "--params-file", str(site_yaml),
            "-p", f"db_path:={core_db}",
            "-r", "/odom:=/edge/perception/pose",
        ])
        spawn_proc("edge_gateway", [
            "ros2", "run", "edge_gateway", "edge_gateway_node",
            "--ros-args",
            "--params-file", str(site_yaml),
            "-r", "/odom:=/edge/perception/pose",
            "-r", "/scan:=/scan",
            "-r", "/cmd_vel:=/edge/cmd_vel_raw",
            "-p", "require_scan:=true",
            "-p", "odom_frame_id:=odom",
            "-p", "base_frame_id:=base_foot",
            "-p", "scan_frame_id:=laser_link",
            "-p", "max_linear_mps:=0.95",
            "-p", "max_angular_radps:=1.60",
            "-p", "max_linear_accel_mps2:=1.25",
            "-p", "max_angular_accel_radps2:=2.60",
            "-p", "enable_path_action:=true",
            "-p", "local_planner:=footprint_follow",
            "-p", "trajectory_tracker:=regulated_pursuit",
            "-p", "dynamic_observer:=none",
            "-p", "dynamic_policy:=none",
            "-p", "vehicle_profile:=/opt/edge/src/edge_gateway/config/footprints/lingao-archive-v1.json",
            "-p", "footprint_margin_m:=0.16",
            "-p", "scan_source_id:=lingao.fused.scan",
            "-p", "scan_calibration:=cal.sdd075.stage1",
            "-p", "scan_origin_x_m:=0.08",
            "-p", "scan_range_resolution_m:=0.02",
        ])
        spawn_proc("edge_adapter_wheeled", [
            sys.executable, "-B", "-m", "ros_adapter.edge_adapter_wheeled",
            "--manifest", str(ROOT / "ros_adapter" / "manifests" / "lingao_orin_nx_wheeled.json"),
            "--mode", "campus_autonomy",
            "--raw-cmd-topic", "/edge/cmd_vel_raw",
            "--safe-cmd-topic", "/cmd_vel",
            "--stop-topic", "/stop_cmd_vel",
            "--odom-topic", "/edge/perception/pose",
            "--scan-topic", "/scan",
        ])
        spawn_proc("survey_providers", [
            sys.executable, "-B", "-m", "exploration.survey_providers",
            "--bind", "127.0.0.1",
            "--port", "8138",
            "--state", str(maps_dir),
            "--role", "all",
        ])
        spawn_proc("agent", [
            sys.executable, "-B", str(ROOT / "agent" / "service.py"),
            "--ros-args", "-r", "/odom:=/edge/perception/pose",
        ], extra_env={
            "EDGE_TASK_DIR": str(task_dir),
            "EDGE_AGENT_BIND": "127.0.0.1",
            "EDGE_PLUGIN_DIR": str(plugins_dir),
            "EDGE_EXTRA_PLUGIN_DIR": str(ROOT / "capabilities" / "hardware-autonomy" / "tools"),
            "EDGE_CONTRACTS_DIR": str(ROOT / "contracts"),
            "EDGE_SKILLS_DIR": str(plugins_dir / "skills"),
            "EDGE_SKILL_WORKFLOWS": "1",
        })
        spawn_proc("survey_service", [
            sys.executable, "-B", "-m", "exploration.survey_service",
        ], extra_env={
            "EDGE_SURVEY_MODE": "attended_hardware",
            "EDGE_HARDWARE_AUTONOMY_ACK": "1",
            "EDGE_AUTO_RELOCALIZE": "1",
            "EDGE_SURVEY_BIND": "127.0.0.1",
            "EDGE_SURVEY_CONFIG": str(site_cfg_path),
            "EDGE_SURVEY_STATE": str(work / "sessions.json"),
            "EDGE_SURVEY_REGISTRY": str(plugins_dir / "runtime"),
            "EDGE_SURVEY_AGENT": "http://127.0.0.1:8090",
            "EDGE_SURVEY_CLEARANCE_TIMEOUT_S": "25",
            "EDGE_ODOM_FRAME": "odom",
        })

        _wait_http("http://127.0.0.1:8090/agent/skills", timeout_s=25.0)
        _wait_http("http://127.0.0.1:8139/status", timeout_s=25.0)
        time.sleep(2.2)  # Allow RegistryObserver to sample all 8 active survey services

        # =====================================================================
        # STAGE 2: Manual FAST-LIVO2 + GPS HD Map Collection & Publication
        # =====================================================================
        hd_payload = _simulate_stage2_manual_collection(work, cal_path)
        pub_receipt = publish_hd_map_to_services(
            hd_payload,
            map_publish_url="http://127.0.0.1:8138/publish",
            survey_register_url="http://127.0.0.1:8139/register-hd-map",
        )
        prior_map_dir = maps_dir / pub_receipt["map_ref"]["id"]

        def launch_bridge(tag: str, *, use_warm_cache: bool = False) -> subprocess.Popen:
            cmd = [
                sys.executable, "-B", "-m", "perception.slam_gnss_bridge",
                "--odom-topic", "/lingao/odom",
                "--livo-odom-topic", "/aft_mapped_to_init",
                "--livo-cloud-topic", "",
                "--republish-pose-topic", "/edge/perception/pose",
                "--rtk-topic", "/rtk/gngga",
                "--prior-map-path", str(prior_map_dir),
                "--origin-lla", str(ORIGIN_LLA[0]), str(ORIGIN_LLA[1]), str(ORIGIN_LLA[2]),
                "--slam-backend", "fast_livo2",
                "--external-scan-fusion",
                "--passthrough-scan-topic", "/unused_raw_scan",
            ]
            if use_warm_cache:
                cmd.extend(["--warm-pose-cache", str(work / f"warm_{tag}.json")])
            return spawn_proc(f"slam_gnss_bridge_{tag}", cmd, extra_env={
                "EDGE_ACTIVE_CALIBRATION_PATH": str(cal_path),
            })

        def wait_agent_task(task_id: str, timeout_s: float = 160.0, mid_hook=None) -> dict:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                task = _http_json("GET", f"http://127.0.0.1:8090/agent/tasks?id={task_id}&limit=1")
                if mid_hook is not None:
                    mid_hook(task)
                if task.get("state") in ("SUCCEEDED", "FAILED", "BLOCKED", "CANCELED"):
                    return task
                time.sleep(0.35)
            raise TimeoutError(f"Task {task_id} timed out after {timeout_s}s")

        # =====================================================================
        # STAGE 3A: Barren Open-Field Cold Boot -> Auto Reloc -> Outdoor + Indoor Nav
        # =====================================================================
        twin.reset_cold_boot(true_x=18.5, true_y=-5.5, true_yaw=2.35, drift_scale=1.032, drift_yaw_per_m=0.0035)
        bridge_3a = launch_bridge("3a", use_warm_cache=False)
        time.sleep(1.5)
        twin.reset_rates()

        t0_3a = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd075-stage3a-open-field",
            "text": "依次前往北侧外场观测站、室内门厅待命点",
        })

        injected_faults = {"spike": False, "livo_jump": False}
        stop1_world_err_m = None

        def hook_3a(_task: dict) -> None:
            with twin.lock:
                dist_m = twin.true_distance_m
                loc_aligned = bool((twin.latest_loc_status or {}).get("aligned"))
            if loc_aligned and dist_m > 1.8 and not injected_faults["spike"]:
                injected_faults["spike"] = True
                twin.inject_multipath_next = True
            if loc_aligned and dist_m > 5.5 and not injected_faults["livo_jump"]:
                injected_faults["livo_jump"] = True
                with twin.lock:
                    twin.inject_livo_jump_offset = 2.40
                    twin.livo_jump_injected_count += 1

        task_3a = wait_agent_task("sdd075-stage3a-open-field", timeout_s=280.0, mid_hook=hook_3a)
        elapsed_3a = round(time.monotonic() - t0_3a, 2)
        survey_3a = _http_json("GET", "http://127.0.0.1:8139/status?task_id=sdd075-stage3a-open-field")["mission"]
        with twin.lock:
            final_3a_world = [round(twin.true_x, 4), round(twin.true_y, 4), round(twin.true_yaw, 4)]
            final_3a_odom = [round(twin.odom_x, 4), round(twin.odom_y, 4), round(twin.odom_yaw, 4)]
            loc_3a = dict(twin.latest_loc_status or {})
            trail_3a = list(twin.world_trail)
        stop2_world_err_m = round(math.hypot(final_3a_world[0] - (-6.8), final_3a_world[1] - 0.0), 4)
        if stop1_world_err_m is None:
            stop1_world_err_m = round(min(math.hypot(px - 13.0, py - 6.5) for px, py in trail_3a), 4)

        bridge_3a.send_signal(signal.SIGTERM)
        bridge_3a.wait(timeout=5.0)

        # =====================================================================
        # STAGE 3B: Indoor NO_FIX Cold Boot -> 0.00m Structural Reloc -> Outdoor Nav
        # =====================================================================
        with twin.lock:
            twin.inject_livo_jump_offset = 0.0
        twin.reset_cold_boot(true_x=-7.5, true_y=-0.8, true_yaw=0.40, drift_scale=1.020, drift_yaw_per_m=0.002)
        bridge_3b = launch_bridge("3b", use_warm_cache=False)
        time.sleep(2.0)  # Allow bridge to receive indoor NO_FIX scan and lock INDOOR_LIVO_MAP_LOCK!

        t0_3b_reloc = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd075-stage3b-indoor-reloc",
            "text": "开机自动重定位",
        })
        task_3b_reloc = wait_agent_task("sdd075-stage3b-indoor-reloc", timeout_s=30.0)
        elapsed_3b_reloc = round(time.monotonic() - t0_3b_reloc, 2)
        with twin.lock:
            indoor_reloc_motion_m = round(twin.max_displacement_from_boot_m, 4)
            loc_3b_reloc = dict(twin.latest_loc_status or {})
        est_3b = (loc_3b_reloc.get("map_pose") or {})
        indoor_reloc_err_m = round(
            math.hypot(float(est_3b.get("x", 99.0)) - (-7.5), float(est_3b.get("y", 99.0)) - (-0.8)),
            4,
        )
        indoor_reloc_yaw_err_deg = round(
            math.degrees(abs(wrap_angle(float(est_3b.get("yaw", 0.0)) - 0.40))),
            2,
        )

        # Now navigate from indoor NO_FIX lobby out through doorway to outdoor East Base (14.0, 0.0)!
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd075-stage3b-indoor-to-outdoor",
            "text": "前往东侧外场基站",
        })
        task_3b_nav = wait_agent_task("sdd075-stage3b-indoor-to-outdoor", timeout_s=220.0)
        with twin.lock:
            final_3b_world = [round(twin.true_x, 4), round(twin.true_y, 4), round(twin.true_yaw, 4)]
            loc_3b_after = dict(twin.latest_loc_status or {})
        east_base_world_err_m = round(math.hypot(final_3b_world[0] - 14.0, final_3b_world[1] - 0.0), 4)

        bridge_3b.send_signal(signal.SIGTERM)
        bridge_3b.wait(timeout=5.0)

        # =====================================================================
        # STAGE 3C: Safety Zero-Motion Block in NO_FIX Featureless Open Field
        # =====================================================================
        with twin.lock:
            twin.jam_gnss = True
        twin.reset_cold_boot(true_x=26.0, true_y=0.0, true_yaw=0.0)
        bridge_3c = launch_bridge("3c", use_warm_cache=False)
        time.sleep(1.2)

        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd075-stage3c-safety-block",
            "text": "前往东侧外场基站",
        })
        task_3c = wait_agent_task("sdd075-stage3c-safety-block", timeout_s=30.0)
        with twin.lock:
            blocked_disp_m = round(twin.max_displacement_from_boot_m, 5)
        bridge_3c.send_signal(signal.SIGTERM)
        bridge_3c.wait(timeout=5.0)

        skills_catalog = _http_json("GET", "http://127.0.0.1:8090/agent/skills")
        res_stop.set()
        res_thread.join(timeout=2.0)

        with twin.lock:
            framerates = {
                "tracking_pose_50hz": twin.rate_pose.summary(),
                "scan_10hz": twin.rate_scan.summary(),
                "rolling_map_5hz": twin.rate_grid.summary(),
                "localization_status_5hz": twin.rate_loc.summary(),
                "active_cmd_vel_20hz": twin.rate_cmd.summary(),
            }
        if monitor_errors or res_thread.is_alive():
            raise RuntimeError(f"incomplete resource monitoring: {monitor_errors}")
        orin_nx_budget_report = {**budget, **sampler.report(), "framerates": framerates,
                                 "cgroup_container_peak_mem_mb": round(memory_peak_mib, 2)}
        observed_nodes = {(p["service"], p["exe"]) for p in orin_nx_budget_report["processes"]}
        missing_services = sampler.expected_services - sampler.peak_by_service.keys()
        if missing_services:
            raise RuntimeError(f"resource sample missing services: {sorted(missing_services)}")
        for name in ("edge_core", "edge_gateway"):
            if (name, name + "_node") not in observed_nodes:
                raise RuntimeError(f"resource sample missing the actual {name} executable")
        if sampler.cpu_windows == 0 or memory_peak_mib <= 0:
            raise RuntimeError("missing process CPU or container memory observations")

        summary = {
            "spec": "SDD-075",
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "stage1_calibration": {
                "calibration_revision": validated_cal["calibration_revision"],
                "verified": validated_cal["verified"],
                "gnss_lever_arm_m": validated_cal["gnss_extrinsics"]["lever_arm_m"],
                "record_sha256": validated_cal["record_sha256"],
            },
            "stage2_manual_hd_map": {
                "map_ref": pub_receipt["map_ref"],
                "rectification_summary": pub_receipt["rectification_summary"],
                "walk_graph_nodes": len(hd_payload["walk_graph"]["nodes"]),
                "walk_graph_edges": len(hd_payload["walk_graph"]["edges"]),
                "hd_tile_count": hd_payload["hd_tiles"]["tile_count"],
                "indoor_reloc_anchors": hd_payload["indoor_reloc_anchors"],
            },
            "stage3a_open_field_cold_boot_and_nav": {
                "task_state": task_3a["state"],
                "planner_provider": task_3a.get("provider"),
                "cold_boot_true_pose_map": [18.5, -5.5, 2.35],
                "cold_boot_odom_pose": [0.0, 0.0, 0.0],
                "relocalization_receipt": survey_3a.get("relocalization_receipt") or survey_3a.get("relocalization"),
                "reloc_bootstrap_distance_m": survey_3a.get("reloc_distance_m", 0.0),
                "stop1_outdoor_world_error_m": stop1_world_err_m,
                "stop2_indoor_world_error_m": stop2_world_err_m,
                "final_world_pose": final_3a_world,
                "final_drifted_odom_pose": final_3a_odom,
                "multipath_outliers_rejected": loc_3a.get("outliers_rejected", 0),
                "livo_degeneration_events_bridged": loc_3a.get("degeneration_events", 0),
                "final_localization_mode": loc_3a.get("mode"),
                "elapsed_s": elapsed_3a,
            },
            "stage3b_indoor_nofix_cold_boot_and_exit_nav": {
                "reloc_task_state": task_3b_reloc["state"],
                "reloc_planner_provider": task_3b_reloc.get("provider"),
                "reloc_method": loc_3b_reloc.get("reloc_method"),
                "reloc_motion_distance_m": indoor_reloc_motion_m,
                "reloc_position_error_m": indoor_reloc_err_m,
                "reloc_yaw_error_deg": indoor_reloc_yaw_err_deg,
                "reloc_elapsed_s": elapsed_3b_reloc,
                "exit_nav_task_state": task_3b_nav["state"],
                "exit_nav_world_error_m": east_base_world_err_m,
                "post_exit_localization_mode": loc_3b_after.get("mode"),
            },
            "stage3c_safety_zero_motion_block": {
                "task_state": task_3c["state"],
                "chassis_displacement_m": blocked_disp_m,
            },
            "orin_nx_resource_and_framerate_telemetry": orin_nx_budget_report,
            "skills_ready": [s["id"] for s in skills_catalog.get("skills", []) if s.get("ready")],
        }
        (artifact_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # Hard acceptance assertions
        assert validated_cal["verified"] is True
        assert pub_receipt["rectification_summary"]["post_rectification_rms_m"] < 0.08
        assert task_3a["state"] == "SUCCEEDED", f"Stage 3A failed: {task_3a}"
        assert str(task_3a.get("provider", "")).startswith("skill/semantic_navigation@"), task_3a.get("provider")
        assert stop1_world_err_m is not None and stop1_world_err_m <= 0.25, f"Stop 1 error too high: {stop1_world_err_m}"
        assert stop2_world_err_m <= 0.20, f"Stop 2 indoor arrival error too high: {stop2_world_err_m}"
        assert loc_3a.get("outliers_rejected", 0) >= 1, "4.8m GPS multipath spike was not rejected"
        assert loc_3a.get("degeneration_events", 0) >= 1, "2.4m FAST-LIVO2 jump was not caught by continuous odom fuser"

        assert task_3b_reloc["state"] == "SUCCEEDED", f"Stage 3B indoor reloc failed: {task_3b_reloc}"
        assert str(task_3b_reloc.get("provider", "")).startswith("skill/outdoor_relocalization@")
        assert indoor_reloc_motion_m == 0.0, f"Indoor structural relocalization moved {indoor_reloc_motion_m}m"
        assert indoor_reloc_err_m <= 0.18, f"Indoor reloc error {indoor_reloc_err_m}m"
        assert task_3b_nav["state"] == "SUCCEEDED", f"Stage 3B indoor->outdoor nav failed: {task_3b_nav}"
        assert east_base_world_err_m <= 0.20, f"East base world error {east_base_world_err_m}m"
        assert loc_3b_after.get("mode") == "RTK_FIXED", f"Expected RTK_FIXED outdoors, got {loc_3b_after.get('mode')}"

        assert task_3c["state"] in ("BLOCKED", "FAILED"), f"Expected safety block, got {task_3c['state']}"
        assert blocked_disp_m == 0.0, f"Zero-motion safety violated: {blocked_disp_m}m"

        # Orin NX resource & real-time frame-rate stability assertions
        assert sampler.peak_sum <= 900 * 2**20, orin_nx_budget_report
        assert framerates["tracking_pose_50hz"]["mean_hz"] >= 44.0, framerates["tracking_pose_50hz"]
        assert framerates["tracking_pose_50hz"]["p50_dt_ms"] <= 26.0, framerates["tracking_pose_50hz"]
        assert framerates["tracking_pose_50hz"]["p95_dt_ms"] <= 95.0, framerates["tracking_pose_50hz"]
        assert framerates["scan_10hz"]["mean_hz"] >= 8.5, framerates["scan_10hz"]
        assert framerates["localization_status_5hz"]["mean_hz"] >= 4.0, framerates["localization_status_5hz"]

        return summary
    finally:
        res_stop.set()
        for p in reversed(procs):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        for p in reversed(procs):
            try:
                p.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait(timeout=3.0)
        executor.shutdown(timeout_sec=1.0)
        twin.destroy_node()
        rclpy.try_shutdown()
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifact-dir",
        default=str(ROOT / "artifacts" / "verification" / "sdd075-outdoor-gnss-reloc-20261203"),
    )
    args = parser.parse_args()
    summary = run_simulation(Path(args.artifact_dir))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
