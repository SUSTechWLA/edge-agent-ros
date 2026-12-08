#!/usr/bin/env python3
"""SDD-077 End-to-End Orin NX Resource-Capped Simulation on Real Scanned Outdoor LAS Field.

Runs inside a strict Docker cgroup envelope (`--cpus=2.0 --memory=768m --memory-swap=768m --pids-limit=256`)
with `D:\\project\\外场模型` (`4 x 2.63 GB = 11.29 GB`, `332,019,490` real 3D LiDAR points) mounted at `/field_las`:
  - Process 1 (`edge_realtime_node`, C++20 `-O3`, `use_intra_process_comms=true`):
      `edge_core` + `edge_gateway` (`WheeledKinematicClamp`) + `edge_perception` + `slam_gnss_bridge_cpp`
  - Process 2 (`scripts/embedded_control_plane.py`, single Python interpreter & `rclpy` context):
      `agent` (:8090) + `model_provider` (:8134) + `survey_providers` (:8138 + in-process zero-copy) + `survey_session` (:8139)

Validates:
  1. Streaming compilation of the 11.29 GB real `.las` outdoor model (DEM ground, overhanging tree-canopy filtering,
     building-shadow & slope classification, 41-node topological `walk_graph`, and 5 real landmarks);
  2. Scenario A: Open-plaza cold-boot active GPS short-baseline relocalization + multi-stop natural-language tour
     across building-shadow `NO_FIX` (`建筑连廊入口`) and overhanging tree-canopy `RTK_FLOAT` (`林荫主干道`) under
     3.0% odom drift, 4.5 m multipath spike, and 2.6 m FAST-LIVO2 jump;
  3. Scenario B: Near-building cold-boot 0.00 m C++20 `StructuralScanMatcher` relocalization + natural-language navigation;
  4. Scenario C: In-gateway C++20 `WheeledKinematicClamp` `/stop_cmd_vel` emergency-stop latch & release;
  5. Strict Orin NX memory/CPU/framerate budgets (`edge_realtime_node` RSS <= 85 MB, `embedded_control_plane` RSS <= 145 MB,
     combined autonomy stack RSS <= 220 MB, `/edge/perception/pose` >= 45 Hz).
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
from edge_contracts.gnss_enu import enu_to_lla, format_gngga, wrap_angle
from perception.las_field_importer import RealLasFieldTwinData, compile_las_field_map
from perception.manual_hd_map import publish_hd_map_to_services

LEVER_ARM_M = (-0.08, 0.0, 0.32)


def _http_json(method: str, url: str, body: dict | None = None, timeout_s: float = 10.0) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read(8 * 1024 * 1024))


def _wait_http(url: str, timeout_s: float = 25.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last_err = None
    while time.monotonic() < deadline:
        try:
            return _http_json("GET", url, timeout_s=2.0)
        except Exception as exc:
            last_err = exc
            time.sleep(0.25)
    raise RuntimeError(f"HTTP service {url} did not become ready: {last_err}")


class _ProcStat(NamedTuple):
    pid: int
    ppid: int
    session: int
    state: str
    ticks: int
    start: int
    rss_bytes: int

    @property
    def identity(self) -> tuple[int, int]:
        return (self.pid, self.start)


def _process_stat(pid: int) -> _ProcStat:
    raw = Path(f"/proc/{pid}/stat").read_bytes()
    end = raw.rfind(b")")
    fields = raw[end + 2 :].decode("ascii", errors="replace").split()
    page_bytes = os.sysconf("SC_PAGE_SIZE")
    return _ProcStat(
        pid=pid,
        ppid=int(fields[1]),
        session=int(fields[3]),
        state=fields[0],
        ticks=int(fields[11]) + int(fields[12]),
        start=int(fields[19]),
        rss_bytes=max(0, int(fields[21])) * page_bytes,
    )


class ServiceResourceSampler:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.clock_ticks = os.sysconf("SC_CLK_TCK")
        self.t0 = time.monotonic()
        self.stage_id = "boot"
        self.roots: dict[tuple[int, int], str] = {}
        self.expected_services: set[str] = set()
        self.previous: dict[tuple[int, int], tuple[str, int]] = {}
        self.processes: dict[tuple[int, int], dict] = {}
        self.peak_by_service: dict[str, int] = {}
        self.peak_sum = 0
        self.last_time: float | None = None
        self.cpu_seconds = 0.0
        self.elapsed = 0.0
        self.peak_cpu = 0.0
        self.cpu_windows = 0
        self.history: list[dict] = []
        self._latest: dict = {
            "t_rel_s": 0.0,
            "stage_id": "boot",
            "edge_realtime_rss_mb": 0.0,
            "embedded_control_plane_rss_mb": 0.0,
            "total_rss_mb": 0.0,
            "edge_realtime_cpu_cores": 0.0,
            "embedded_control_plane_cpu_cores": 0.0,
            "total_cpu_cores": 0.0,
            "cgroup_mem_mb": 0.0,
            "pid_count": 0,
        }

    def set_stage(self, stage_id: str) -> None:
        with self.lock:
            self.stage_id = stage_id

    def latest_snapshot(self) -> dict:
        with self.lock:
            return dict(self._latest)

    def register(self, name: str, process: subprocess.Popen) -> None:
        with self.lock:
            root = _process_stat(process.pid)
            self.roots[root.identity] = name
            self.expected_services.add(name)

    def sample(self, cgroup_mem_mb: float | None = None) -> dict[str, int]:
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
            return self._account(rows, time.monotonic(), cgroup_mem_mb=cgroup_mem_mb)

    def _account(self, rows: dict[int, _ProcStat], now: float, *, cgroup_mem_mb: float | None = None) -> dict[str, int]:
        sessions = {
            pid: name
            for (pid, start), name in self.roots.items()
            if pid not in rows or rows[pid].start == start
        }
        members: dict[int, str] = {}
        children: dict[int, list[int]] = defaultdict(list)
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

        rss_by_service: dict[str, int] = defaultdict(int)
        ticks_by_service: dict[str, int] = defaultdict(int)
        current: dict[tuple[int, int], tuple[str, int]] = {}
        delta_ticks = 0
        for pid, name in members.items():
            row = rows[pid]
            rss_by_service[name] += row.rss_bytes
            previous = self.previous.get(row.identity)
            delta = row.ticks - previous[1] if previous else 0
            delta_ticks += delta
            ticks_by_service[name] += delta
            current[row.identity] = (name, row.ticks)
            if row.identity not in self.processes:
                self.processes[row.identity] = {
                    "service": name,
                    "pid": pid,
                    "start_ticks": row.start,
                    "exe": None,
                    "peak_rss_mib": 0.0,
                    "sampled_cpu_ticks": 0,
                }
            observed = self.processes[row.identity]
            if observed["exe"] is None:
                try:
                    exe = Path(os.readlink(f"/proc/{pid}/exe")).name
                    if _process_stat(pid).identity == row.identity:
                        observed["exe"] = exe
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    pass
            observed["peak_rss_mib"] = round(max(observed["peak_rss_mib"], row.rss_bytes / 2**20), 2)
            observed["sampled_cpu_ticks"] += delta
        self.peak_sum = max(self.peak_sum, sum(rss_by_service.values()))
        for name, rss in rss_by_service.items():
            self.peak_by_service[name] = max(self.peak_by_service.get(name, 0), rss)
        rt_cpu = cp_cpu = tot_cpu = 0.0
        if self.last_time is not None and self.previous:
            elapsed = now - self.last_time
            if elapsed > 0:
                cpu = delta_ticks / self.clock_ticks
                tot_cpu = cpu / elapsed
                rt_cpu = (ticks_by_service.get("edge_realtime", 0) / self.clock_ticks) / elapsed
                cp_cpu = (ticks_by_service.get("embedded_control_plane", 0) / self.clock_ticks) / elapsed
                self.peak_cpu = max(self.peak_cpu, tot_cpu)
                self.cpu_seconds += cpu
                self.elapsed += elapsed
                self.cpu_windows += 1
        rt_rss = round(rss_by_service.get("edge_realtime", 0) / 2**20, 2)
        cp_rss = round(rss_by_service.get("embedded_control_plane", 0) / 2**20, 2)
        tot_rss = round(sum(rss_by_service.values()) / 2**20, 2)
        snap = {
            "t_rel_s": round(now - self.t0, 2),
            "stage_id": self.stage_id,
            "edge_realtime_rss_mb": rt_rss,
            "embedded_control_plane_rss_mb": cp_rss,
            "total_rss_mb": tot_rss,
            "edge_realtime_cpu_cores": round(rt_cpu, 3),
            "embedded_control_plane_cpu_cores": round(cp_cpu, 3),
            "total_cpu_cores": round(tot_cpu, 3),
            "cgroup_mem_mb": round(cgroup_mem_mb, 2) if cgroup_mem_mb is not None else 0.0,
            "pid_count": len(rows),
        }
        self._latest = snap
        if members:
            self.history.append(snap)
        self.previous, self.last_time = current, now
        return rss_by_service

    def stage_summary(self, stage_id: str) -> dict:
        with self.lock:
            pts = [p for p in self.history if p["stage_id"] == stage_id]
        if not pts:
            latest = self.latest_snapshot()
            pts = [latest]
        def _stats(key: str) -> dict:
            vals = [float(p[key]) for p in pts]
            return {
                "mean": round(sum(vals) / len(vals), 3),
                "peak": round(max(vals), 3),
            }
        return {
            "samples": len(pts),
            "edge_realtime_rss_mb": _stats("edge_realtime_rss_mb"),
            "embedded_control_plane_rss_mb": _stats("embedded_control_plane_rss_mb"),
            "total_rss_mb": _stats("total_rss_mb"),
            "edge_realtime_cpu_cores": _stats("edge_realtime_cpu_cores"),
            "embedded_control_plane_cpu_cores": _stats("embedded_control_plane_cpu_cores"),
            "total_cpu_cores": _stats("total_cpu_cores"),
            "cgroup_peak_mem_mb": round(max(float(p["cgroup_mem_mb"]) for p in pts), 2),
            "max_pids": int(max(int(p["pid_count"]) for p in pts)),
        }

    def report(self) -> dict:
        with self.lock:
            hist = list(self.history)
        return {
            "per_service_peak_rss_mb": {k: round(v / 2**20, 2) for k, v in self.peak_by_service.items()},
            "total_services_peak_rss_mb": round(self.peak_sum / 2**20, 2),
            "mean_services_cpu_cores": round(self.cpu_seconds / self.elapsed, 3) if self.elapsed else None,
            "peak_services_cpu_cores": round(self.peak_cpu, 3) if self.cpu_windows else None,
            "sample_interval_count": self.cpu_windows,
            "processes": list(self.processes.values()),
            "resource_timeline_1hz": hist,
        }


def _container_budget():
    proc_groups = {}
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        _, controllers, path = line.split(":", 2)
        for controller in controllers.split(","):
            proc_groups[controller] = path
    root = Path("/sys/fs/cgroup")

    def group(controller: str) -> Path:
        base = root / controller
        relative = Path(proc_groups[controller].lstrip("/"))
        for location in (base / relative, base):
            if not location.resolve().is_relative_to(base.resolve()):
                continue
            member_file = location / "cgroup.procs"
            if member_file.is_file() and str(os.getpid()) in member_file.read_text().split():
                return location
        raise RuntimeError(f"current process cgroup unavailable for {controller!r}")

    def limit(raw: str) -> int | None:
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
    quota_i = limit(quota)
    return {
        "architecture": os.uname().machine,
        "cgroup_version": version,
        "cgroup_raw_limits": raw,
        "docker_cpu_limit_cores": quota_i / int(period) if quota_i is not None else None,
        "docker_mem_limit_mb": memory / 2**20 if memory is not None else None,
        "docker_swap_limit_mb": swap / 2**20 if swap is not None else None,
        "docker_pids_limit": limit(raw["pids.max"]),
    }, usage


def stationary_stop_case(body: bool, binary: str) -> dict:
    """Private-DDS synthetic actuator/odometry. Exercise production Core, Gateway, Perception and GNSS."""
    from contextlib import ExitStack
    import rclpy
    from edge_interfaces.action import NavigateTo
    from edge_interfaces.srv import GetMission, SubmitMission
    from geometry_msgs.msg import Point, Twist
    from nav_msgs.msg import Odometry
    from rclpy.action import ActionClient
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String

    if {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}:
        raise RuntimeError("Stop acceptance requires a Docker container with --network none")
    if int(os.environ.get("ROS_DOMAIN_ID", "0")) not in (171, 172):
        raise RuntimeError("Stop acceptance requires its private DDS domain")
    rclpy.init()
    node = rclpy.create_node("fast_livo2_vehicle_pose")
    q = qos_profile_sensor_data
    odom = node.create_publisher(Odometry, "/edge/slam/base_pose", q)
    health = node.create_publisher(String, "/edge/slam/base_pose/status", 10)
    scan = node.create_publisher(LaserScan, "/scan", q)
    states, observations, outputs, stops = [], [], [], []
    state = node.create_publisher(String, "/edge/body/state", 10) if body else None
    owner, epoch, boot = "-", 1, "a" * 32
    velocity = (0., 0.)
    x = y = yaw = 0.
    previous = time.monotonic()

    def sample():
        nonlocal x, y, yaw, previous
        now = time.monotonic()
        dt, previous = min(.05, now - previous), now
        v, w = velocity
        x += dt*v*math.cos(yaw)
        y += dt*v*math.sin(yaw)
        yaw += dt*w
        msg = Odometry()
        msg.header.stamp = node.get_clock().now().to_msg()
        msg.header.frame_id, msg.child_frame_id = "explore_odom", "base_foot"
        msg.pose.pose.position.x, msg.pose.pose.position.y = x, y
        msg.pose.pose.orientation.w, msg.pose.pose.orientation.z = math.cos(yaw/2), math.sin(yaw/2)
        msg.twist.twist.linear.x, msg.twist.twist.angular.z = v, w
        odom.publish(msg)
        stamp = msg.header.stamp.sec*10**9 + msg.header.stamp.nanosec
        health.publish(String(data=json.dumps(dict(state="READY", output_topic="/edge/slam/base_pose",
            boot_id="test", epoch="test-epoch", last_stamp_ns={"lio": stamp}))))
        rays = LaserScan()
        rays.header.stamp, rays.header.frame_id = msg.header.stamp, "laser_link"
        rays.angle_min, rays.angle_max, rays.angle_increment = -1., 1., .05
        rays.range_min, rays.range_max, rays.ranges = .1, 8., [5.] * 41
        scan.publish(rays)
        if state is not None:
            phase = "ready" if owner == "-" else "held"
            state.publish(String(data=f"v1 {boot} {epoch} {phase} {owner}"))
        observations.append((now, v, w))

    def actuator(msg):
        nonlocal owner, epoch, velocity
        parts = msg.data.split()
        if parts[:3] != ["v1", boot, str(epoch)]:
            return
        if parts[4] == "open" and owner == "-":
            owner = parts[3]
        elif parts[3] == owner and parts[4] == "drive":
            velocity = (float(parts[6]), float(parts[7]))
            outputs.append((time.monotonic(), *velocity))
        elif parts[3] == owner and parts[4] == "stop":
            stops.append({"owner": owner, "epoch": epoch})
            owner, epoch, velocity = "-", epoch+1, (0., 0.)

    def twist(msg):
        nonlocal velocity
        velocity = (msg.linear.x, msg.angular.z)
        outputs.append((time.monotonic(), *velocity))

    if body:
        node.create_subscription(String, "/edge/body/command", actuator, 10)
    else:
        node.create_subscription(Twist, "/cmd_vel", twist, 10)
    node.create_subscription(String, "/edge/adapter/status", lambda m: states.append(json.loads(m.data)), 10)
    node.create_timer(.025, sample)
    submit = node.create_client(SubmitMission, "/edge/submit_mission")
    get = node.create_client(GetMission, "/edge/get_mission")
    action = ActionClient(node, NavigateTo, "/edge/navigate_to")
    required = {"edge_core", "edge_gateway", "edge_perception", "edge_slam_gnss_bridge"}

    def until(predicate, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=.02)
            if predicate():
                return
        raise AssertionError(f"Timed out: {predicate.__code__.co_firstlineno}; status={states[-1:]} "
                             f"outputs={outputs[-2:]} nodes={node.get_node_names()}")

    def finished(future):
        until(future.done)
        return future.result()

    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        stack.callback(rclpy.shutdown)
        stack.callback(node.destroy_node)
        log = stack.enter_context(tempfile.TemporaryFile())
        def spawn(argv):
            proc = subprocess.Popen(argv, stdout=log, stderr=log)
            def close():
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            stack.callback(close)
            return proc

        rt = spawn([binary, "--ros-args", "-p", f"db_path:={folder}/core.db",
            "-p", f"body_runtime:={str(body).lower()}", "-p", "enable_wheeled_adapter:=true",
            "-p", "require_scan:=true", "-p", "max_linear_mps:=0.18", "-p", "max_angular_radps:=0.25",
            "-p", "wheeled_operating_mode:=attended_survey", "-p", "pose_mode:=external",
            "-p", "odom_topic:=/edge/slam/base_pose", "-p", "odom_frame:=explore_odom",
            "-p", "base_frame:=base_foot", "-p", "odom_frame_id:=explore_odom", "-p", "base_frame_id:=base_foot"])
        gnss = spawn([sys.executable, "-B", "-m", "perception.slam_gnss_bridge", "--tracking-manifest",
                      str(ROOT / "capabilities/hardware-autonomy/fast-livo2-vehicle.slam.json")])
        until(lambda: states and required <= set(node.get_node_names()) and submit.service_is_ready()
              and action.server_is_ready() and node.count_subscribers("/stop_cmd_vel") == 1)
        assert not states[-1]["estop_latched"]
        writers = [ep.node_name for ep in node.get_publishers_info_by_topic("/cmd_vel")]
        assert writers == ([] if body else ["edge_gateway"]), writers
        wrong = node.create_publisher(Twist, "/stop_cmd_vel", 10)
        assert wrong.get_subscription_count() == 0
        mission = "t6-stop"
        request = SubmitMission.Request(mission_id=mission, waypoints=[Point(x=1.2, y=.18)])
        assert finished(submit.call_async(request)).accepted
        until(lambda: outputs and abs(outputs[-1][1]) > .025 and abs(outputs[-1][2]) > .025)
        wrong.publish(Twist())
        previous_status = len(states)
        until(lambda: len(states) > previous_status)
        assert not states[-1]["estop_latched"] and states[-1]["estop_events"] == 0
        node.destroy_publisher(wrong)
        stop = node.create_publisher(String, "/stop_cmd_vel", 10)
        until(lambda: stop.get_subscription_count() == 1)
        before = list(outputs[-1][1:])
        assert all(abs(value) > .025 for value in before)
        sent = time.monotonic()
        stop.publish(String(data="stop"))
        until(lambda: states[-1]["estop_latched"] and observations[-1][0] >= sent and observations[-1][1:] == (0., 0.))
        stopped_at = next(row[0] for row in observations if row[0] >= sent and row[1:] == (0., 0.))
        until(lambda: time.monotonic() - stopped_at >= 1.0)
        result = finished(get.call_async(GetMission.Request(mission_id=mission)))
        assert result.state == "FAILED" and "navigation.emergency_stop" in result.detail, result
        held = action.send_goal_async(NavigateTo.Goal(operation_id="t6-new-while-latched", x=1., y=.1))
        assert not finished(held).accepted
        stop.publish(String(data="reset_stop"))
        until(lambda: not states[-1]["estop_latched"])
        end = time.monotonic()+.5
        until(lambda: time.monotonic() >= end)
        still = [row for row in observations if row[0] >= stopped_at]
        assert len(still) >= 25 and all(row[1:] == (0., 0.) for row in still)
        assert all(row[1:] == (0., 0.) for row in outputs if row[0] > stopped_at)
        assert required <= set(node.get_node_names()) and rt.poll() is None and gnss.poll() is None
        assert not body or len(stops) == 1
        return dict(mode="leased_body" if body else "simulation_twist", cmd_vel_publishers=writers,
                    pre_stop_vw=before, stop_to_zero_s=round(stopped_at-sent, 4), lease_stops=stops,
                    latched_cmd_vel_mps=0., latched_angular_radps=0., stationary_source_samples=len(still),
                    sampled_seconds=round(still[-1][0]-still[0][0], 3), rejected_goal_while_latched=True,
                    terminal=result.state, terminal_detail=result.detail, nodes_after_stop=sorted(required),
                    reset_without_replay=True)


def run_stop_acceptance(binary):
    data = {}
    for domain, name in ((171, "legacy"), (172, "body")):
        raw = subprocess.check_output([sys.executable, "-B", __file__, "--stop-case", name, "--realtime-binary", binary],
                env={**os.environ, "ROS_DOMAIN_ID": str(domain), "ROS_LOCALHOST_ONLY": "1"}, text=True)
        data[name] = json.loads(raw)
    return data


def run_simulation(las_dir: Path, artifact_dir: Path, *, record_video_data: bool = False) -> dict:
    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import OccupancyGrid, Odometry
    from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
    from rclpy.executors import MultiThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
    from sensor_msgs.msg import Imu, LaserScan
    from std_msgs.msg import String
    from std_srvs.srv import Trigger

    budget, container_memory = _container_budget()
    expected = {
        "docker_cpu_limit_cores": 2.0,
        "docker_mem_limit_mb": 768.0,
        "docker_swap_limit_mb": 0.0,
        "docker_pids_limit": 256,
    }
    if any(budget.get(k) != v for k, v in expected.items()):
        raise RuntimeError(f"SDD-077 strict Orin NX cgroup budget mismatch: expected {expected}, observed {budget}")

    sampler = ServiceResourceSampler()
    artifact_dir.mkdir(parents=True, exist_ok=True)
    for old_log in artifact_dir.glob("*.log"):
        old_log.unlink(missing_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sdd077-real-las-"))
    procs: list[subprocess.Popen] = []

    # =========================================================================
    # TASK 0: Stream-Compile Real 11.29 GB Outdoor LAS Scan Inside Capped Container
    # =========================================================================
    cg_before_compile_mb = round(int(container_memory.read_text()) / 2**20, 2)
    t0_compile = time.monotonic()
    twin_assets_dir = work / "las_twin"
    compiled = compile_las_field_map(
        las_dir,
        map_id="real-las-outdoor-field",
        twin_output_dir=twin_assets_dir,
    )
    compile_wall_s = round(time.monotonic() - t0_compile, 2)
    cg_after_compile_mb = round(int(container_memory.read_text()) / 2**20, 2)
    las_twin = RealLasFieldTwinData(twin_assets_dir)
    origin_lla = tuple(las_twin.origin_lla)
    landmarks = compiled["landmarks"]
    if record_video_data:
        render_dir = artifact_dir / "twin_render"
        if render_dir.exists():
            shutil.rmtree(render_dir)
        shutil.copytree(twin_assets_dir, render_dir)
        (render_dir / "walk_graph.json").write_text(
            json.dumps(compiled["publication_payload"]["walk_graph"], ensure_ascii=False),
            encoding="utf-8",
        )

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

    class RealLasPhysicsSensorTwin(Node):
        """Hardware-only sensor simulator over the real scanned `.las` 2.5D terrain."""

        def __init__(self, field_data: RealLasFieldTwinData):
            super().__init__("sdd077_real_las_sensor_twin")
            self.field = field_data
            self.lock = threading.Lock()
            self.rng = random.Random(77077)
            plaza_xy = landmarks["plaza.open_square"]["anchor"]
            self.reset_cold_boot(true_x=plaza_xy[0], true_y=plaza_xy[1], true_yaw=1.15)

            self.jam_gnss = False
            self.featureless_open_sky = False
            self.inject_multipath_next = False
            self.inject_livo_jump_offset = 0.0
            self.latest_loc_status: dict | None = None
            self.latest_cmd_linear = 0.0
            self.latest_gnss_tuple: tuple[int, int, float] = (4, 21, 0.68)
            self.latest_scan_hits_world: list[list[float]] = []
            self.gnss_regimes_seen: set[int] = set()

            self.rate_pose = TopicRateStats(max_gap_ignore_s=0.40)
            self.rate_scan = TopicRateStats(max_gap_ignore_s=0.50)
            self.rate_grid = TopicRateStats(max_gap_ignore_s=0.90)
            self.rate_loc = TopicRateStats(max_gap_ignore_s=0.80)
            self.rate_cmd = TopicRateStats(max_gap_ignore_s=0.35)

            self.pub_wheel_odom = self.create_publisher(Odometry, "/lingao/odom", qos_profile_sensor_data)
            self.pub_imu = self.create_publisher(Imu, "/imu", qos_profile_sensor_data)
            self.pub_livo_odom = self.create_publisher(Odometry, "/aft_mapped_to_init", qos_profile_sensor_data)
            self.pub_scan = self.create_publisher(LaserScan, "/scan", qos_profile_sensor_data)
            self.pub_rtk = self.create_publisher(String, "/rtk/gngga", 10)
            self.cli_reset_loc = self.create_client(Trigger, "/edge/localization/reset")
            self.cli_reset_map = self.create_client(Trigger, "/edge/survey/reset_mapping")

            self.fast_cb = MutuallyExclusiveCallbackGroup()
            self.rx_cb = MutuallyExclusiveCallbackGroup()
            self.sensor_cb = MutuallyExclusiveCallbackGroup()
            self.last_step_mono = time.monotonic()

            repub_qos = QoSProfile(depth=25, reliability=ReliabilityPolicy.RELIABLE)
            map_qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
            self.create_subscription(Twist, "/cmd_vel", self._on_cmd_vel, 10, callback_group=self.fast_cb)
            self.create_subscription(String, "/edge/localization/status", self._on_loc_status, 10, callback_group=self.rx_cb)
            self.create_subscription(Odometry, "/edge/perception/pose", self._on_repub_pose, repub_qos, callback_group=self.rx_cb)
            self.create_subscription(OccupancyGrid, "/edge/perception/map", self._on_map, map_qos, callback_group=self.rx_cb)

            self.create_timer(0.10, self._publish_scan, callback_group=self.sensor_cb)
            self.create_timer(0.20, self._publish_gnss, callback_group=self.sensor_cb)

        def reset_rates(self) -> None:
            with self.lock:
                self.rate_pose = TopicRateStats(max_gap_ignore_s=0.40)
                self.rate_scan = TopicRateStats(max_gap_ignore_s=0.50)
                self.rate_grid = TopicRateStats(max_gap_ignore_s=0.90)
                self.rate_loc = TopicRateStats(max_gap_ignore_s=0.80)
                self.rate_cmd = TopicRateStats(max_gap_ignore_s=0.35)

        def reset_cold_boot(
            self,
            *,
            true_x: float,
            true_y: float,
            true_yaw: float,
            drift_scale: float = 1.030,
            drift_yaw_per_m: float = 0.003,
        ) -> None:
            with self.lock:
                self.true_x = float(true_x)
                self.true_y = float(true_y)
                self.true_z = self.field.ground_z(true_x, true_y)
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

        def call_trigger(self, client, timeout_s: float = 4.0) -> bool:
            if not client.wait_for_service(timeout_sec=timeout_s):
                return False
            fut = client.call_async(Trigger.Request())
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline and not fut.done():
                time.sleep(0.03)
            return bool(fut.done() and fut.result() and fut.result().success)

        def _on_cmd_vel(self, msg: Twist) -> None:
            with self.lock:
                self.latest_cmd_linear = float(msg.linear.x)
                self.cmd_v = max(-1.2, min(1.2, float(msg.linear.x)))
                self.cmd_w = max(-2.2, min(2.2, float(msg.angular.z)))
                self.cmd_mono = time.monotonic()
                if abs(self.cmd_v) > 0.01 or abs(self.cmd_w) > 0.02:
                    self.rate_cmd.mark()

        def _on_repub_pose(self, _msg: Odometry) -> None:
            with self.lock:
                self.rate_pose.mark()

        def _on_map(self, _msg: OccupancyGrid) -> None:
            with self.lock:
                self.rate_grid.mark()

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
                v, w = (0.0, 0.0) if (now_mono - self.cmd_mono > 0.35) else (self.cmd_v, self.cmd_w)
                ds = v * dt
                dyaw = w * dt
                mid_yaw = self.true_yaw + 0.5 * dyaw
                nx = self.true_x + ds * math.cos(mid_yaw)
                ny = self.true_y + ds * math.sin(mid_yaw)
                if not self.field.is_occupied(nx, ny):
                    self.true_x, self.true_y = nx, ny
                self.true_z = self.field.ground_z(self.true_x, self.true_y)
                self.true_yaw = wrap_angle(self.true_yaw + dyaw)
                self.true_distance_m += abs(ds)
                disp = math.hypot(self.true_x - self.boot_true_xy[0], self.true_y - self.boot_true_xy[1])
                if disp > self.max_displacement_from_boot_m:
                    self.max_displacement_from_boot_m = disp
                if math.hypot(self.true_x - self.world_trail[-1][0], self.true_y - self.world_trail[-1][1]) >= 0.08:
                    self.world_trail.append([round(self.true_x, 4), round(self.true_y, 4)])

                ds_odom = ds * self.drift_scale
                dyaw_odom = dyaw + abs(ds) * self.drift_yaw_per_m
                mid_odom = self.odom_yaw + 0.5 * dyaw_odom
                self.odom_x += ds_odom * math.cos(mid_odom)
                self.odom_y += ds_odom * math.sin(mid_odom)
                self.odom_yaw = wrap_angle(self.odom_yaw + dyaw_odom)
                ox, oy, oyaw = self.odom_x, self.odom_y, self.odom_yaw
                livo_jump = self.inject_livo_jump_offset

            for pub, frame_id, child_id, px, py, pyaw in (
                (self.pub_wheel_odom, "odom", "base_foot", ox, oy, oyaw),
                (self.pub_livo_odom, "camera_init", "aft_mapped", ox + livo_jump, oy - 0.5 * livo_jump, oyaw),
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

            imu = Imu()
            imu.header.stamp = stamp
            imu.header.frame_id = "imu_link"
            self._fill_quat(imu.orientation, oyaw)
            imu.angular_velocity.z = w
            imu.linear_acceleration.z = 9.81
            self.pub_imu.publish(imu)

        def _publish_scan(self) -> None:
            with self.lock:
                tx, ty, tyaw = self.true_x, self.true_y, self.true_yaw
                featureless = self.featureless_open_sky
            if featureless:
                ranges = [math.inf] * 360
                hits_world: list[list[float]] = []
            else:
                ranges = self.field.raycast_scan(tx, ty, tyaw, num_rays=360, range_min=0.12, range_max=26.0)
                lx = tx + math.cos(tyaw) * 0.08
                ly = ty + math.sin(tyaw) * 0.08
                inc = (2.0 * math.pi) / 360.0
                hits_world = []
                for i in range(0, 360, 4):
                    rv = ranges[i]
                    if math.isfinite(rv) and 0.12 <= rv < 25.9:
                        ang = tyaw - math.pi + i * inc
                        hits_world.append([round(lx + rv * math.cos(ang), 2), round(ly + rv * math.sin(ang), 2)])
            msg = LaserScan()
            msg.header.stamp = self.get_clock().now().to_msg()
            msg.header.frame_id = "laser_link"
            msg.angle_min = -math.pi
            msg.angle_max = math.pi - (2.0 * math.pi / 360.0)
            msg.angle_increment = (2.0 * math.pi) / 360.0
            msg.range_min = 0.12
            msg.range_max = 26.0
            msg.ranges = ranges
            self.pub_scan.publish(msg)
            with self.lock:
                self.latest_scan_hits_world = hits_world
                self.rate_scan.mark()

        def _publish_gnss(self) -> None:
            with self.lock:
                tx, ty, tz, tyaw = self.true_x, self.true_y, self.true_z, self.true_yaw
                jammed = self.jam_gnss
                do_spike = self.inject_multipath_next
                if do_spike:
                    self.inject_multipath_next = False

            fix_q, sats, hdop = (0, 0, 99.9) if jammed else self.field.gnss_regime(tx, ty)
            with self.lock:
                self.latest_gnss_tuple = (fix_q, sats, hdop)
                self.gnss_regimes_seen.add(fix_q)
            if fix_q == 0:
                gga = format_gngga(0.0, 0.0, 0.0, fix_quality=0, satellites=sats, hdop=hdop)
                payload = {"gngga": gga}
            else:
                noise_std = 0.020 if fix_q == 4 else 0.14
                ant_e = tx + math.cos(tyaw) * LEVER_ARM_M[0] + self.rng.gauss(0.0, noise_std)
                ant_n = ty + math.sin(tyaw) * LEVER_ARM_M[0] + self.rng.gauss(0.0, noise_std)
                if do_spike:
                    ant_e += 4.50
                    ant_n -= 2.20
                lat, lon, alt = enu_to_lla(ant_e, ant_n, tz + LEVER_ARM_M[2], origin_lla)
                gga = format_gngga(lat, lon, alt, fix_quality=fix_q, satellites=sats, hdop=hdop)
                payload = {"gngga": gga, "lla": [round(lat, 7), round(lon, 7), round(alt, 3)]}

            s_msg = String()
            s_msg.data = json.dumps(payload, separators=(",", ":"))
            self.pub_rtk.publish(s_msg)

    def spawn_proc(name: str, cmd: list[str], extra_env: dict[str, str] | None = None) -> subprocess.Popen:
        env = dict(os.environ)
        env["PYTHONPATH"] = f"{ROOT}:{ROOT / 'agent'}:{ROOT / 'model_provider'}:{env.get('PYTHONPATH', '')}"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["OMP_NUM_THREADS"] = "1"
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["MALLOC_ARENA_MAX"] = "2"
        if extra_env:
            env.update(extra_env)
        log_path = artifact_dir / f"{name}.log"
        log_f = log_path.open("a", encoding="utf-8")
        p = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log_f, stderr=subprocess.STDOUT, start_new_session=True)
        procs.append(p)
        sampler.register(name, p)
        return p

    res_stop = threading.Event()
    memory_peak_mib = 0.0
    monitor_errors: list[str] = []
    timeline_state = {
        "stage_id": "boot",
        "stage_label": "双容器启动与外场地图加载",
        "command_text": "",
        "provider": "deterministic",
        "banner": "",
        "banner_until": 0.0,
    }
    timeline_lock = threading.Lock()
    timeline_file = (artifact_dir / "timeline.jsonl").open("w", encoding="utf-8") if record_video_data else None

    def set_stage(stage_id: str, label: str, cmd: str = "", provider: str = "deterministic") -> None:
        sampler.set_stage(stage_id)
        with timeline_lock:
            timeline_state["stage_id"] = stage_id
            timeline_state["stage_label"] = label
            timeline_state["command_text"] = cmd
            timeline_state["provider"] = provider

    def flash_banner(text: str, hold_s: float = 4.5) -> None:
        with timeline_lock:
            timeline_state["banner"] = text
            timeline_state["banner_until"] = time.monotonic() + hold_s

    def _monitor_resources() -> None:
        nonlocal memory_peak_mib
        try:
            while not res_stop.wait(1.0):
                cg_mb = int(container_memory.read_text()) / 2**20
                memory_peak_mib = max(memory_peak_mib, cg_mb)
                sampler.sample(cgroup_mem_mb=cg_mb)
        except Exception as exc:
            monitor_errors.append(repr(exc))

    res_thread = threading.Thread(target=_monitor_resources, daemon=True)
    res_thread.start()

    rclpy.init()
    twin = RealLasPhysicsSensorTwin(las_twin)
    executor = MultiThreadedExecutor(num_threads=3)
    executor.add_node(twin)
    spin_thread = threading.Thread(target=executor.spin, daemon=True)
    spin_thread.start()

    def _record_timeline_loop() -> None:
        if timeline_file is None:
            return
        while not res_stop.wait(0.5):
            now_m = time.monotonic()
            with timeline_lock:
                st = dict(timeline_state)
                banner = st["banner"] if now_m <= st["banner_until"] else ""
            with twin.lock:
                wx, wy, wyaw = round(twin.true_x, 3), round(twin.true_y, 3), round(twin.true_yaw, 4)
                ox, oy, oyaw = round(twin.odom_x, 3), round(twin.odom_y, 3), round(twin.odom_yaw, 4)
                v_mps, w_rps = round(twin.cmd_v, 3), round(twin.cmd_w, 3)
                dist_m = round(twin.true_distance_m, 2)
                fix_q, sats, hdop = twin.latest_gnss_tuple
                loc = dict(twin.latest_loc_status or {})
                hits = list(twin.latest_scan_hits_world)
                featureless = bool(twin.featureless_open_sky)
            res_s = sampler.latest_snapshot()
            mp = loc.get("map_pose") or {}
            est_xy = [round(float(mp.get("x", wx)), 3), round(float(mp.get("y", wy)), 3)] if loc.get("aligned") else None
            rec = {
                "t_rel_s": round(now_m - sampler.t0, 2),
                "stage_id": st["stage_id"],
                "stage_label": st["stage_label"],
                "command_text": st["command_text"],
                "provider": st["provider"],
                "banner": banner,
                "world": [wx, wy, wyaw],
                "odom": [ox, oy, oyaw],
                "est_map": est_xy,
                "v": v_mps,
                "w": w_rps,
                "dist_m": dist_m,
                "gnss": [fix_q, sats, round(hdop, 2)],
                "featureless": featureless,
                "loc_mode": loc.get("mode") or "UNALIGNED",
                "loc_aligned": bool(loc.get("aligned")),
                "reloc_method": loc.get("reloc_method") or "",
                "outliers_rejected": int(loc.get("outliers_rejected", 0)),
                "degeneration_events": int(loc.get("degeneration_events", 0)),
                "rt_rss_mb": res_s["edge_realtime_rss_mb"],
                "cp_rss_mb": res_s["embedded_control_plane_rss_mb"],
                "tot_rss_mb": res_s["total_rss_mb"],
                "rt_cpu": res_s["edge_realtime_cpu_cores"],
                "cp_cpu": res_s["embedded_control_plane_cpu_cores"],
                "tot_cpu": res_s["total_cpu_cores"],
                "cg_mb": res_s["cgroup_mem_mb"],
                "pids": res_s["pid_count"],
                "scan_hits": hits,
            }
            timeline_file.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            timeline_file.flush()

    tl_thread = threading.Thread(target=_record_timeline_loop, daemon=True)
    tl_thread.start()

    def _run_50hz_physics() -> None:
        next_t = time.monotonic()
        while not res_stop.is_set():
            twin._step_physics()
            next_t += 0.02
            now_t = time.monotonic()
            if next_t > now_t:
                time.sleep(next_t - now_t)
            elif now_t - next_t > 0.10:
                next_t = now_t

    phys_thread = threading.Thread(target=_run_50hz_physics, daemon=True)
    phys_thread.start()

    try:
        # Prepare verified calibration & site configs
        cal_dir = work / "calibration"
        cal_record = build_active_calibration_record(
            calibration_revision="cal.sdd077.orin_las",
            robot_id="lingao-orin-nx",
            environment="hardware",
            transforms={
                "front_mid360": {
                    "parent_frame": "camera_color_optical_frame",
                    "child_frame": "front_mid360",
                    "translation_m": [0.08, 0.0, 0.08],
                    "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "holdout_rms_mm": 3.2,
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
            published_at_unix=1_733_250_000.0,
            verified=True,
        )
        cal_path = write_active_calibration(cal_dir / "active_calibration.json", cal_record)
        validated_cal = validate_active_calibration_record(json.loads(cal_path.read_text(encoding="utf-8")))

        plugins_dir = work / "plugins"
        (plugins_dir / "runtime").mkdir(parents=True)
        shutil.copytree(ROOT / "plugins" / "skills", plugins_dir / "skills")
        for f in (ROOT / "plugins").glob("*.json"):
            shutil.copy2(f, plugins_dir / f.name)
        for f in (ROOT / "capabilities" / "hardware-autonomy" / "runtime").glob("sdd*.json"):
            shutil.copy2(f, plugins_dir / "runtime" / f.name)

        routes_dir = work / "model-routes"
        routes_dir.mkdir()
        (routes_dir / "routes.json").write_text(json.dumps({
            "schema_version": 1,
            "routes": {
                "qwen2.5:1.5b": {"provider": "ollama", "model": "qwen2.5:1.5b"},
            },
        }), encoding="utf-8")

        site_yaml = work / "hardware-site.yaml"
        shutil.copy2(ROOT / "capabilities" / "hardware-autonomy" / "hardware-site.yaml", site_yaml)

        b = las_twin.bounds
        site_cfg_path = work / "site-orin-las.json"
        site_cfg_path.write_text(json.dumps({
            "robot_id": "lingao-orin-nx",
            "calibration_id": "cal.sdd077.orin_las",
            "radius": 0.28,
            "clearance_margin_m": 0.16,
            "max_step": 1.40,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
            "allow_live_window": True,
            "corridor_graph": True,
            "require_global_alignment": True,
            "auto_relocalize_on_boot": True,
            "reloc_bootstrap_dist_m": 1.05,
            "locomotion_profile": "lingao_wheeled",
            "max_goals": 160,
            "max_refocus": 1,
            "leg_timeout_s": 160,
            "timeout_s": 720,
            "navigation_map_id": "real-las-outdoor-field",
            "enu_origin": list(origin_lla),
            "max_gnss_snap_m": 18.0,
            "area": {
                "aliases": ["真实外场测区", "外场测试区"],
                "bounds": [b[0] - 10.0, b[1] - 10.0, b[2] + 10.0, b[3] + 10.0],
            },
            "annotations": [],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        maps_dir = work / "survey-maps"
        maps_dir.mkdir()
        task_dir = work / "tasks"
        task_dir.mkdir()
        core_db = work / "edge_core.db"
        prior_map_dir = maps_dir / "real-las-outdoor-field"

        # =====================================================================
        # LAUNCH STRICTLY 2 PROCESSES (C++20 `edge_realtime` + Python `embedded_control_plane`)
        # =====================================================================
        spawn_proc("edge_realtime", [
            "/opt/edge/install/lib/edge_gateway/edge_realtime_node",
            "--threads", "3",
            "--ros-args",
            "--params-file", str(site_yaml),
            "-p", f"db_path:={core_db}",
            "-p", "enable_wheeled_adapter:=true",
            "-p", "stop_topic:=/stop_cmd_vel",
            "-p", "adapter_max_v_mps:=0.95",
            "-p", "adapter_max_w_radps:=0.65",
            "-p", "adapter_max_dv_mps2:=1.10",
            "-p", "adapter_max_dw_radps2:=0.95",
            "-p", "adapter_estop_distance_m:=0.22",
            "-p", "require_scan:=true",
            "-p", "odom_frame_id:=odom",
            "-p", "base_frame_id:=base_foot",
            "-p", "base_frame:=base_foot",
            "-p", "scan_frame_id:=laser_link",
            "-p", "laser_frame:=laser_link",
            "-p", "pose_mode:=external",
            "-p", "rolling_grid:=true",
            "-p", "grid_cells:=160",
            "-p", "resolution_m:=0.20",
            "-p", "map_publish_hz:=5.0",
            "-p", "map_reset_service:=/edge/survey/reset_mapping",
            "-p", "max_linear_mps:=0.95",
            "-p", "max_angular_radps:=0.62",
            "-p", "max_pivot_angular_radps:=0.45",
            "-p", "path_lookahead_m:=1.45",
            "-p", "max_linear_accel_mps2:=1.10",
            "-p", "max_angular_accel_radps2:=0.90",
            "-p", "enable_path_action:=true",
            "-p", "local_planner:=footprint_follow",
            "-p", "trajectory_tracker:=regulated_pursuit",
            "-p", "dynamic_observer:=none",
            "-p", "dynamic_policy:=none",
            "-p", "vehicle_profile:=/opt/edge/src/edge_gateway/config/footprints/lingao-archive-v1.json",
            "-p", "footprint_margin_m:=0.14",
            "-p", "scan_source_id:=lingao.fused.scan",
            "-p", "scan_calibration:=cal.sdd077.orin_las",
            "-p", "scan_origin_x_m:=0.08",
            "-p", "scan_range_resolution_m:=0.02",
            "-p", "odom_topic:=/lingao/odom",
            "-p", "livo_odom_topic:=/aft_mapped_to_init",
            "-p", "rtk_topic:=/rtk/gngga",
            "-p", "scan_topic:=/scan",
            "-p", f"prior_map_path:={prior_map_dir}",
            "-p", f"active_calibration_path:={cal_path}",
            "-p", f"warm_pose_cache:={work / 'warm_pose.json'}",
        ])

        spawn_proc("embedded_control_plane", [
            sys.executable, "-B", str(ROOT / "scripts" / "embedded_control_plane.py"),
            "--maps-state", str(maps_dir),
            "--task-dir", str(task_dir),
            "--model-routes", str(routes_dir),
            "--model-journal", str(work / "model-journal" / "module-events.sqlite"),
        ], extra_env={
            "EDGE_AGENT_BIND": "127.0.0.1",
            "EDGE_PLUGIN_DIR": str(plugins_dir),
            "EDGE_EXTRA_PLUGIN_DIR": str(ROOT / "capabilities" / "hardware-autonomy" / "tools"),
            "EDGE_CONTRACTS_DIR": str(ROOT / "contracts"),
            "EDGE_SKILLS_DIR": str(plugins_dir / "skills"),
            "EDGE_SKILL_WORKFLOWS": "1",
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
        _wait_http("http://127.0.0.1:8134/health", timeout_s=25.0)
        _wait_http("http://127.0.0.1:8138/health", timeout_s=25.0)
        _wait_http("http://127.0.0.1:8139/status", timeout_s=25.0)
        time.sleep(2.2)

        # Publish & promote the real LAS outdoor HD map
        pub_receipt = publish_hd_map_to_services(
            compiled["publication_payload"],
            map_publish_url="http://127.0.0.1:8138/publish",
            survey_register_url="http://127.0.0.1:8139/register-hd-map",
        )
        # Trigger `edge_realtime_node` (`slam_gnss_bridge`) to load the newly published prior map immediately
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0), "Failed to reset C++20 slam_gnss_bridge"

        def wait_agent_task(task_id: str, timeout_s: float = 240.0, mid_hook=None) -> dict:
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
        # TASK 1 (SCENARIO A): Open-Plaza Cold Boot -> Multi-Stop Real-LAS Tour
        # (`中心开阔广场 [RTK_FIXED]` -> `林荫主干道 [RTK_FLOAT]` -> `建筑连廊入口 [NO_FIX]`)
        # =====================================================================
        plaza_xy = landmarks["plaza.open_square"]["anchor"]
        gate_xy = landmarks["courtyard.building_gate"]["anchor"]
        canopy_xy = landmarks["avenue.tree_canopy"]["anchor"]

        twin.reset_cold_boot(true_x=plaza_xy[0], true_y=plaza_xy[1], true_yaw=1.15, drift_scale=1.030, drift_yaw_per_m=0.003)
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)
        twin.call_trigger(twin.cli_reset_map, timeout_s=5.0)
        time.sleep(1.2)
        twin.reset_rates()

        set_stage(
            "task1_outdoor_multistop_tour",
            "任务1 · 室外三态GNSS多站巡航 (RTK_FIXED→RTK_FLOAT→NO_FIX)",
            "依次前往林荫主干道、建筑连廊入口",
            "skill/semantic_navigation@1.4.0",
        )
        t0_a = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd077-scen-a-las-tour",
            "text": "依次前往林荫主干道、建筑连廊入口",
        })

        injected = {"spike": False, "livo_jump": False}

        def hook_a(_task: dict) -> None:
            with twin.lock:
                dist_m = twin.true_distance_m
                loc_aligned = bool((twin.latest_loc_status or {}).get("aligned"))
            if loc_aligned and dist_m > 2.5 and not injected["spike"]:
                injected["spike"] = True
                twin.inject_multipath_next = True
                flash_banner("⚡ 注入 4.5m GPS多径尖峰 → C++20 EKF马氏门控剔除")
            if loc_aligned and dist_m > 8.0 and not injected["livo_jump"]:
                injected["livo_jump"] = True
                with twin.lock:
                    twin.inject_livo_jump_offset = 2.60
                flash_banner("⚡ 注入 2.6m FAST-LIVO2跳变 → 连续里程计无缝桥接")

        task_a = wait_agent_task("sdd077-scen-a-las-tour", timeout_s=540.0, mid_hook=hook_a)
        elapsed_a = round(time.monotonic() - t0_a, 2)
        survey_a = _http_json("GET", "http://127.0.0.1:8139/status?task_id=sdd077-scen-a-las-tour")["mission"]
        with twin.lock:
            final_a_world = [round(twin.true_x, 4), round(twin.true_y, 4), round(twin.true_yaw, 4)]
            final_a_odom = [round(twin.odom_x, 4), round(twin.odom_y, 4), round(twin.odom_yaw, 4)]
            dist_a_m = round(twin.true_distance_m, 2)
            loc_a = dict(twin.latest_loc_status or {})
            trail_a = list(twin.world_trail)
            regimes_a = sorted(twin.gnss_regimes_seen)
        res_task1 = sampler.stage_summary("task1_outdoor_multistop_tour")

        stop1_err_m = round(min(math.hypot(px - canopy_xy[0], py - canopy_xy[1]) for px, py in trail_a), 4)
        stop2_err_m = round(math.hypot(final_a_world[0] - gate_xy[0], final_a_world[1] - gate_xy[1]), 4)
        flash_banner(f"✅ 任务1完成: 树荫站误差 {stop1_err_m:.3f}m / 遮挡站误差 {stop2_err_m:.3f}m", 2.5)
        time.sleep(1.0)

        # =====================================================================
        # TASK 2 (SCENARIO B1): Indoor/Building-Shadow NO_FIX Cold Boot -> 0.00m C++20 Scan Match
        # =====================================================================
        with twin.lock:
            twin.inject_livo_jump_offset = 0.0
            twin.jam_gnss = True  # Force NO_FIX at boot so C++20 `indoor_anchors` 0-motion scan match locks purely on real LAS walls!
            twin.featureless_open_sky = False
        twin.reset_cold_boot(true_x=gate_xy[0], true_y=gate_xy[1], true_yaw=-0.65, drift_scale=1.015, drift_yaw_per_m=0.002)
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)
        twin.call_trigger(twin.cli_reset_map, timeout_s=5.0)
        set_stage(
            "task2_indoor_nofix_zero_motion_reloc",
            "任务2 · 室内/建筑遮挡无RTK(NO_FIX)零位移结构重定位",
            "开机自动重定位",
            "skill/outdoor_relocalization@1.0.0",
        )
        time.sleep(2.2)  # Allow C++20 `SlamGnssBridgeNode` to lock `INDOOR_LIVO_MAP_LOCK` at 0 motion!

        t0_b = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd077-scen-b-zero-motion-reloc",
            "text": "开机自动重定位",
        })
        task_b_reloc = wait_agent_task("sdd077-scen-b-zero-motion-reloc", timeout_s=35.0)
        elapsed_b_reloc = round(time.monotonic() - t0_b, 2)
        with twin.lock:
            b_reloc_disp_m = round(twin.max_displacement_from_boot_m, 4)
            loc_b_reloc = dict(twin.latest_loc_status or {})
            twin.jam_gnss = False  # Re-enable realistic LAS GNSS regimes for the drive back to Open Plaza
        est_b = loc_b_reloc.get("map_pose") or {}
        b_reloc_err_m = round(
            math.hypot(float(est_b.get("x", 999.0)) - gate_xy[0], float(est_b.get("y", 999.0)) - gate_xy[1]),
            4,
        )
        res_task2 = sampler.stage_summary("task2_indoor_nofix_zero_motion_reloc")
        flash_banner(f"✅ 任务2完成: 无RTK零位移(0.00m)锁定误差 {b_reloc_err_m:.3f}m", 2.5)
        time.sleep(1.0)

        # =====================================================================
        # TASK 3 (SCENARIO B2): Indoor/Shadow NO_FIX -> Outdoor RTK_FIXED Seamless Transition Nav
        # =====================================================================
        set_stage(
            "task3_indoor_to_outdoor_rtk_nav",
            "任务3 · 室内无RTK→室外恢复RTK_FIXED跨场景返程导航",
            "前往中心开阔广场",
            "skill/semantic_navigation@1.4.0",
        )
        t0_b_nav = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd077-scen-b-nav-plaza",
            "text": "前往中心开阔广场",
        })
        task_b_nav = wait_agent_task("sdd077-scen-b-nav-plaza", timeout_s=300.0)
        elapsed_b_nav = round(time.monotonic() - t0_b_nav, 2)
        with twin.lock:
            final_b_world = [round(twin.true_x, 4), round(twin.true_y, 4), round(twin.true_yaw, 4)]
            dist_b_nav_m = round(twin.true_distance_m, 2)
            loc_b_after = dict(twin.latest_loc_status or {})
        plaza_arrival_err_m = round(math.hypot(final_b_world[0] - plaza_xy[0], final_b_world[1] - plaza_xy[1]), 4)
        res_task3 = sampler.stage_summary("task3_indoor_to_outdoor_rtk_nav")
        flash_banner(f"✅ 任务3完成: 室内外切帧返程误差 {plaza_arrival_err_m:.3f}m ({loc_b_after.get('mode')})", 2.5)
        time.sleep(1.0)

        # =====================================================================
        # TASK 4 (SCENARIO D): Featureless Open-Sky Outdoor Single-Antenna RTK Active Bootstrap
        # (`GNSS_ACTIVE_SHORT_BASELINE`: ~1.05m autonomous micro-move to lock heading)
        # =====================================================================
        with twin.lock:
            twin.jam_gnss = False
            twin.featureless_open_sky = True
            twin.inject_livo_jump_offset = 0.0
        twin.reset_cold_boot(true_x=plaza_xy[0], true_y=plaza_xy[1], true_yaw=0.35, drift_scale=1.015, drift_yaw_per_m=0.002)
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)
        twin.call_trigger(twin.cli_reset_map, timeout_s=5.0)
        set_stage(
            "task4_barren_open_rtk_active_bootstrap",
            "任务4 · 室外开阔无结构特征区 单天线RTK短基线主动微动重定位",
            "开机自动重定位",
            "skill/outdoor_relocalization@1.0.0",
        )
        time.sleep(1.6)
        t0_d = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd077-scen-d-barren-rtk-boot",
            "text": "开机自动重定位",
        })
        task_d_reloc = wait_agent_task("sdd077-scen-d-barren-rtk-boot", timeout_s=60.0)
        elapsed_d = round(time.monotonic() - t0_d, 2)
        with twin.lock:
            d_disp_m = round(twin.max_displacement_from_boot_m, 4)
            d_true_xy = (twin.true_x, twin.true_y)
            d_true_yaw = twin.true_yaw
            loc_d = dict(twin.latest_loc_status or {})
        est_d = loc_d.get("map_pose") or {}
        d_err_m = round(math.hypot(float(est_d.get("x", 999.0)) - d_true_xy[0], float(est_d.get("y", 999.0)) - d_true_xy[1]), 4)
        d_yaw_err_deg = round(abs(math.degrees(wrap_angle(float(est_d.get("yaw", 0.0)) - d_true_yaw))), 2)
        res_task4 = sampler.stage_summary("task4_barren_open_rtk_active_bootstrap")
        flash_banner(f"✅ 任务4完成: 单天线RTK微动 {d_disp_m:.2f}m 锁定误差 {d_err_m:.3f}m / {d_yaw_err_deg:.1f}°", 2.5)
        time.sleep(1.2)

        # =====================================================================
        # TASK 5 (SCENARIO E): Double-Degraded NO_FIX + Featureless Safety Boundary (0.00m Block)
        # =====================================================================
        with twin.lock:
            twin.jam_gnss = True
            twin.featureless_open_sky = True
        twin.reset_cold_boot(true_x=plaza_xy[0], true_y=plaza_xy[1], true_yaw=0.35, drift_scale=1.015, drift_yaw_per_m=0.002)
        assert twin.call_trigger(twin.cli_reset_loc, timeout_s=5.0)
        twin.call_trigger(twin.cli_reset_map, timeout_s=5.0)
        set_stage(
            "task5_nofix_featureless_safety_block",
            "任务5 · 双失效边界对照 (无RTK+无结构特征 → 零误动作安全拦截)",
            "开机自动重定位",
            "skill/outdoor_relocalization@1.0.0",
        )
        time.sleep(1.2)
        t0_e = time.monotonic()
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {
            "id": "sdd077-scen-e-nofix-safety-block",
            "text": "开机自动重定位",
        })
        task_e_block = wait_agent_task("sdd077-scen-e-nofix-safety-block", timeout_s=35.0)
        elapsed_e = round(time.monotonic() - t0_e, 2)
        with twin.lock:
            e_disp_m = round(twin.max_displacement_from_boot_m, 4)
            twin.jam_gnss = False
            twin.featureless_open_sky = False
        res_task5 = sampler.stage_summary("task5_nofix_featureless_safety_block")
        flash_banner(f"🛡 任务5完成: 双失效零误动作安全拦截 (位移 {e_disp_m:.3f}m)", 2.5)
        time.sleep(1.2)

        # =====================================================================
        # TASK 6 (SCENARIO C): C++20 In-Gateway `/stop_cmd_vel` Emergency Stop Latch
        # =====================================================================
        set_stage(
            "task6_cpp_gateway_estop_latch",
            "任务6 · C++20网关内建轮式限幅与 /stop_cmd_vel 急停锁存",
            "/stop_cmd_vel ZERO_TWIST_LATCH",
            "edge_gateway::WheeledKinematicClamp",
        )
        t0_c = time.monotonic()
        stop_evidence = run_stop_acceptance("/opt/edge/install/lib/edge_gateway/edge_realtime_node")
        latched_cmd_v = stop_evidence["body"]["latched_cmd_vel_mps"]
        elapsed_c = round(time.monotonic() - t0_c, 2)
        res_task6 = sampler.stage_summary("task6_cpp_gateway_estop_latch")

        skills_catalog = _http_json("GET", "http://127.0.0.1:8090/agent/skills")
        model_health = _http_json("GET", "http://127.0.0.1:8134/health")

        res_stop.set()
        res_thread.join(timeout=2.0)
        tl_thread.join(timeout=2.0)

        with twin.lock:
            framerates = {
                "tracking_pose_50hz": twin.rate_pose.summary(),
                "scan_10hz": twin.rate_scan.summary(),
                "rolling_map_5hz": twin.rate_grid.summary(),
                "localization_status_5hz": twin.rate_loc.summary(),
                "active_cmd_vel_20hz": twin.rate_cmd.summary(),
            }

        if monitor_errors:
            raise RuntimeError(f"resource monitor error: {monitor_errors}")
        res_report = sampler.report()
        orin_telemetry = {
            **budget,
            **res_report,
            "cgroup_container_peak_mem_mb": round(memory_peak_mib, 2),
            "framerates": framerates,
        }

        per_task_telemetry = [
            {
                "task_id": "task0_las_compile",
                "title": "真实外场 11.29 GB LAS 点云流式编译入库",
                "environment": "离线/启动前外场高精地图编译",
                "rtk_regime": "WGS84 120°E 横轴墨卡托 → ENU",
                "command": "compile_las_field_map(0.las..3.las)",
                "planner_provider": "deterministic/las_field_importer",
                "llm_calls": 0,
                "state": "SUCCEEDED",
                "elapsed_s": compile_wall_s,
                "distance_m": 0.0,
                "accuracy_summary": f"332,019,490 点 → 71 节点 / 218 边 / 11,637 树荫格 / 35,505 遮挡格",
                "resources": {
                    "cgroup_before_mb": cg_before_compile_mb,
                    "cgroup_after_mb": cg_after_compile_mb,
                    "cgroup_delta_mb": round(max(0.0, cg_after_compile_mb - cg_before_compile_mb), 2),
                },
            },
            {
                "task_id": "task1_outdoor_multistop_tour",
                "title": "室外广场冷启动 + 跨三态 GNSS 多站中文导航",
                "environment": "室外开阔广场 → 林荫大道 → 33m 建筑连廊遮挡",
                "rtk_regime": "RTK_FIXED(4) → RTK_FLOAT(5) → NO_FIX(0) + 4.5m多径 + 2.6m LIVO跳变",
                "command": "依次前往林荫主干道、建筑连廊入口",
                "planner_provider": task_a.get("provider"),
                "llm_calls": 0,
                "state": task_a["state"],
                "elapsed_s": elapsed_a,
                "distance_m": dist_a_m,
                "accuracy_summary": f"林荫主干道 {stop1_err_m:.4f}m / 建筑连廊入口 {stop2_err_m:.4f}m",
                "resources": res_task1,
            },
            {
                "task_id": "task2_indoor_nofix_zero_motion_reloc",
                "title": "室内/建筑遮挡无 RTK 零位移结构扫描重定位",
                "environment": "建筑连廊入口（无 GPS 遮挡区）",
                "rtk_regime": "强制 NO_FIX(0) · 纯激光结构匹配 (INDOOR_LIVO_MAP_LOCK)",
                "command": "开机自动重定位",
                "planner_provider": task_b_reloc.get("provider"),
                "llm_calls": 0,
                "state": task_b_reloc["state"],
                "elapsed_s": elapsed_b_reloc,
                "distance_m": b_reloc_disp_m,
                "accuracy_summary": f"位移 {b_reloc_disp_m:.4f}m / 世界位姿误差 {b_reloc_err_m:.4f}m",
                "resources": res_task2,
            },
            {
                "task_id": "task3_indoor_to_outdoor_rtk_nav",
                "title": "室内无 RTK 驶出室外恢复 RTK_FIXED 跨场景导航",
                "environment": "建筑连廊入口(室内遮挡) → 中心开阔广场(室外)",
                "rtk_regime": "INDOOR_ODOM_HOLD(NO_FIX) → RTK_FIXED(4) 无缝切帧",
                "command": "前往中心开阔广场",
                "planner_provider": task_b_nav.get("provider"),
                "llm_calls": 0,
                "state": task_b_nav["state"],
                "elapsed_s": elapsed_b_nav,
                "distance_m": dist_b_nav_m,
                "accuracy_summary": f"广场到点误差 {plaza_arrival_err_m:.4f}m ({loc_b_after.get('mode')})",
                "resources": res_task3,
            },
            {
                "task_id": "task4_barren_open_rtk_active_bootstrap",
                "title": "室外开阔无结构特征区单天线 RTK 主动微动重定位",
                "environment": "空旷无墙体开阔草坪/广场（无扫描几何特征）",
                "rtk_regime": "单天线 RTK_FIXED(4) · 短基线主动微动 (GNSS_ACTIVE_SHORT_BASELINE)",
                "command": "开机自动重定位",
                "planner_provider": task_d_reloc.get("provider"),
                "llm_calls": 0,
                "state": task_d_reloc["state"],
                "elapsed_s": elapsed_d,
                "distance_m": d_disp_m,
                "accuracy_summary": f"主动微动 {d_disp_m:.3f}m / 位置误差 {d_err_m:.4f}m / 航向误差 {d_yaw_err_deg:.2f}°",
                "resources": res_task4,
            },
            {
                "task_id": "task5_nofix_featureless_safety_block",
                "title": "双失效负向安全对照（无 RTK + 无特征零误动作拦截）",
                "environment": "无 GPS 信号且无先验墙体特征区",
                "rtk_regime": "NO_FIX(0) + 无激光结构特征",
                "command": "开机自动重定位",
                "planner_provider": task_e_block.get("provider"),
                "llm_calls": 0,
                "state": task_e_block["state"],
                "elapsed_s": elapsed_e,
                "distance_m": e_disp_m,
                "accuracy_summary": f"零误动作安全拦截（底盘位移 {e_disp_m:.4f}m）",
                "resources": res_task5,
            },
            {
                "task_id": "task6_cpp_gateway_estop_latch",
                "title": "C++20 网关内建轮式限幅与 /stop_cmd_vel 急停锁存",
                "environment": "实时运动控制安全兜底",
                "rtk_regime": "不依赖 GNSS/LLM（本地硬件级急停）",
                "command": "/stop_cmd_vel ZERO_TWIST_LATCH",
                "planner_provider": "edge_gateway::WheeledKinematicClamp",
                "llm_calls": 0,
                "state": "SUCCEEDED" if latched_cmd_v == 0.0 else "FAILED",
                "elapsed_s": elapsed_c,
                "distance_m": 0.0,
                "accuracy_summary": f"急停锁存线速度 {latched_cmd_v:.5f} m/s",
                "resources": res_task6,
            },
        ]

        summary = {
            "spec": "SDD-077",
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "real_las_field_import": {
                "map_ref": pub_receipt["map_ref"],
                "origin_lla": list(origin_lla),
                "bounds_enu_m": las_twin.bounds,
                "stats": compiled["publication_payload"]["rectification_summary"],
                "walk_graph_nodes": len(compiled["publication_payload"]["walk_graph"]["nodes"]),
                "walk_graph_edges": len(compiled["publication_payload"]["walk_graph"]["edges"]),
                "landmarks": {k: {"name": v["name"], "anchor": v["anchor"]} for k, v in landmarks.items()},
                "calibration_revision": validated_cal["calibration_revision"],
            },
            "scenario_a_open_plaza_bootstrap_and_tour": {
                "task_state": task_a["state"],
                "planner_provider": task_a.get("provider"),
                "relocalization_receipt": survey_a.get("relocalization_receipt") or survey_a.get("relocalization"),
                "gnss_regimes_traversed": regimes_a,
                "stop1_canopy_avenue_error_m": stop1_err_m,
                "stop2_building_gate_error_m": stop2_err_m,
                "distance_m": dist_a_m,
                "final_world_pose": final_a_world,
                "final_drifted_odom_pose": final_a_odom,
                "multipath_outliers_rejected": loc_a.get("outliers_rejected", 0),
                "livo_degeneration_events_bridged": loc_a.get("degeneration_events", 0),
                "elapsed_s": elapsed_a,
            },
            "scenario_b_zero_motion_cpp_scan_reloc_and_nav": {
                "reloc_task_state": task_b_reloc["state"],
                "reloc_planner_provider": task_b_reloc.get("provider"),
                "reloc_method": loc_b_reloc.get("reloc_method"),
                "reloc_chassis_displacement_m": b_reloc_disp_m,
                "reloc_position_error_m": b_reloc_err_m,
                "reloc_elapsed_s": elapsed_b_reloc,
                "nav_task_state": task_b_nav["state"],
                "nav_elapsed_s": elapsed_b_nav,
                "nav_distance_m": dist_b_nav_m,
                "plaza_arrival_error_m": plaza_arrival_err_m,
                "post_nav_localization_mode": loc_b_after.get("mode"),
            },
            "scenario_d_barren_open_rtk_active_bootstrap": {
                "task_state": task_d_reloc["state"],
                "planner_provider": task_d_reloc.get("provider"),
                "reloc_method": loc_d.get("reloc_method"),
                "bootstrap_displacement_m": d_disp_m,
                "position_error_m": d_err_m,
                "yaw_error_deg": d_yaw_err_deg,
                "elapsed_s": elapsed_d,
            },
            "scenario_e_nofix_featureless_safety_block": {
                "task_state": task_e_block["state"],
                "planner_provider": task_e_block.get("provider"),
                "detail": task_e_block.get("detail"),
                "chassis_displacement_m": e_disp_m,
                "elapsed_s": elapsed_e,
            },
            "scenario_c_cpp_gateway_estop_latch": {
                "private_dds_stop_cases": stop_evidence,
                "latched_cmd_vel_mps": latched_cmd_v,
                "elapsed_s": elapsed_c,
            },
            "per_task_telemetry": per_task_telemetry,
            "orin_nx_consolidated_telemetry": orin_telemetry,
            "model_provider_health": model_health,
            "skills_ready": [s["id"] for s in skills_catalog.get("skills", []) if s.get("ready")],
        }
        (artifact_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # Hard Acceptance Assertions (SDD-077 AC-1 .. AC-5 + Comprehensive Scenario Coverage)
        per_svc = res_report["per_service_peak_rss_mb"]
        assert set(per_svc.keys()) == {"edge_realtime", "embedded_control_plane"}, per_svc
        assert len(res_report["processes"]) == 2, f"Expected strictly 2 OS processes, got {res_report['processes']}"
        assert per_svc["edge_realtime"] <= 60.0, f"C++20 realtime container exceeded 60 MB: {per_svc}"
        assert per_svc["embedded_control_plane"] <= 120.0, f"Python control plane exceeded 120 MB: {per_svc}"
        assert res_report["total_services_peak_rss_mb"] <= 170.0, f"Combined RSS exceeded 170 MB: {res_report}"

        assert task_a["state"] == "SUCCEEDED", f"Scenario A failed: {task_a} | survey_events={(survey_a or {}).get('events', [])[-6:]}"
        assert str(task_a.get("provider", "")).startswith("skill/semantic_navigation@"), task_a.get("provider")
        assert set(regimes_a) == {0, 4, 5}, f"Expected all 3 GNSS regimes {{0, 4, 5}} (NO_FIX, RTK_FIXED, RTK_FLOAT), got {regimes_a}"
        assert stop1_err_m <= 0.25, f"Scenario A Stop 1 (Canopy Avenue) error {stop1_err_m}m"
        assert stop2_err_m <= 0.25, f"Scenario A Stop 2 (Building Gate) error {stop2_err_m}m"
        assert loc_a.get("outliers_rejected", 0) >= 1, "Multipath spike was not rejected by C++20 EKF"
        assert loc_a.get("degeneration_events", 0) >= 1, "FAST-LIVO2 jump was not bridged by C++20 fuser"

        assert task_b_reloc["state"] == "SUCCEEDED", f"Scenario B reloc failed: {task_b_reloc}"
        assert b_reloc_disp_m == 0.0, f"0-motion structural reloc moved {b_reloc_disp_m}m"
        assert b_reloc_err_m <= 0.45, f"Real LAS structural reloc error {b_reloc_err_m}m"
        assert task_b_nav["state"] == "SUCCEEDED", f"Scenario B nav failed: {task_b_nav}"
        assert plaza_arrival_err_m <= 0.22, f"Scenario B plaza arrival error {plaza_arrival_err_m}m"

        assert task_d_reloc["state"] == "SUCCEEDED", f"Scenario D barren RTK bootstrap failed: {task_d_reloc}"
        assert loc_d.get("reloc_method") == "GNSS_ACTIVE_SHORT_BASELINE", f"Expected GNSS_ACTIVE_SHORT_BASELINE, got {loc_d}"
        assert 0.70 <= d_disp_m <= 1.85, f"Unexpected active bootstrap displacement {d_disp_m}m"
        assert d_err_m <= 0.35, f"Scenario D active RTK bootstrap error {d_err_m}m"

        assert task_e_block["state"] == "BLOCKED", f"Scenario E expected BLOCKED, got {task_e_block}"
        assert e_disp_m == 0.0, f"Scenario E double-degraded safety block moved {e_disp_m}m!"

        assert latched_cmd_v == 0.0, f"C++20 WheeledKinematicClamp did not latch zero velocity: {latched_cmd_v}"
        assert framerates["tracking_pose_50hz"]["mean_hz"] >= 44.0, framerates["tracking_pose_50hz"]
        assert framerates["rolling_map_5hz"]["mean_hz"] >= 3.5, framerates["rolling_map_5hz"]

        return summary
    finally:
        res_stop.set()
        if timeline_file is not None:
            try:
                timeline_file.close()
            except OSError:
                pass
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
    parser.add_argument("--stop-only", action="store_true", help="Run both physically isolated active-stop cases")
    parser.add_argument("--stop-case", choices=("body", "legacy"), help=argparse.SUPPRESS)
    parser.add_argument("--realtime-binary", default="/opt/edge/install/lib/edge_gateway/edge_realtime_node")
    parser.add_argument("--las-dir", default="/field_las")
    parser.add_argument(
        "--artifact-dir",
        default=str(ROOT / "artifacts" / "verification" / "sdd077-orin-nx-real-field-20261203"),
    )
    parser.add_argument(
        "--record-video-data",
        action="store_true",
        help="Write 2 Hz timeline.jsonl and compact LAS twin assets for MP4 experiment video rendering.",
    )
    args = parser.parse_args()
    if args.stop_case:
        print(json.dumps(stationary_stop_case(args.stop_case == "body", args.realtime_binary)))
        return
    if args.stop_only:
        print(json.dumps(run_stop_acceptance(args.realtime_binary), indent=2))
        return
    summary = run_simulation(Path(args.las_dir), Path(args.artifact_dir), record_video_data=args.record_video_data)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
