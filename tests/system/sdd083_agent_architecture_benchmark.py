#!/usr/bin/env python3
"""SDD-083 Acceptance & 3-Way Edge Agent Architecture Benchmark (Docker ROS 2).

Compiles `edge_core` (with embedded `CoreHttpBridge`) and standalone C++20
`edge_agent_supervisor` (zero ROS / zero Python), then verifies AC-2, AC-3, and AC-4:
  - AC-2: C++20 `edge_core_node` embedded `CoreHttpBridge` parity with ROS 2 `/odom`
          and `/edge/{submit,get,cancel}_mission` with zero extra DDS participants;
  - AC-3: Standalone C++20 `edge_agent_supervisor` end-to-end 0-LLM status read,
          declarative Skill HTTP tool dispatch, compound-task safety block, and WAL crash recovery;
  - AC-4: Head-to-head real Linux `/proc` measurement of:
          1) Legacy Python `agent/service.py` (with `rclpy` + CycloneDDS)
          2) Zero-`rclpy` Python `agent/service.py` (via `CoreHttpBridge` + bounded thread pool)
          3) Native C++20 `edge_agent_supervisor` (via `CoreHttpBridge`, zero Python / zero ROS)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts.core_bridge import CoreBridgeClient


def _http_json(method: str, url: str, body: dict | None = None, timeout_s: float = 5.0) -> tuple[int, dict]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=timeout_s) as resp:
        return resp.status, json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))


def _wait_health(url: str, timeout_s: float = 15.0) -> tuple[float, dict]:
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    last_err = None
    while time.perf_counter() < deadline:
        try:
            code, data = _http_json("GET", url, timeout_s=1.5)
            if code == 200:
                return round((time.perf_counter() - t0) * 1000.0, 2), data
        except Exception as exc:
            last_err = exc
            time.sleep(0.02)
    raise RuntimeError(f"Service {url} failed to start: {last_err}")


def _proc_metrics(pid: int) -> dict:
    rss_kb = 0
    vm_hwm_kb = 0
    threads = 0
    for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("VmRSS:"):
            rss_kb = int(line.split()[1])
        elif line.startswith("VmHWM:"):
            vm_hwm_kb = int(line.split()[1])
        elif line.startswith("Threads:"):
            threads = int(line.split()[1])
    return {
        "rss_mib": round(rss_kb / 1024.0, 2),
        "peak_rss_mib": round(vm_hwm_kb / 1024.0, 2),
        "threads": threads,
    }


def _benchmark_http(base_url: str, n_health: int = 120, concurrency: int = 12) -> dict:
    def _one(_i: int) -> float:
        t0 = time.perf_counter()
        code, _ = _http_json("GET", base_url + "/agent/health", timeout_s=5.0)
        assert code == 200
        return (time.perf_counter() - t0) * 1000.0

    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        dts = sorted(ex.map(_one, range(n_health)))
    p50 = dts[len(dts) // 2]
    p99 = dts[min(len(dts) - 1, int(0.99 * len(dts)))]
    return {
        "requests": n_health,
        "concurrency": concurrency,
        "p50_ms": round(p50, 3),
        "p99_ms": round(p99, 3),
        "max_ms": round(dts[-1], 3),
    }


class _MockSurveyNavHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        self.server.calls.append({"path": self.path, "body": body})
        reply = {
            "operation_id": body.get("operation_id", ""),
            "state": "SUCCEEDED",
            "detail": "mock navigated to " + body["arguments"].get("place", ""),
        }
        raw = json.dumps(reply, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> None:
    artifact_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "artifacts" / "verification" / "sdd083-agent-architecture-20261204"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sdd083-bench-"))

    # 1. Start mock survey navigation tool on :8139
    mock_nav = HTTPServer(("127.0.0.1", 8139), _MockSurveyNavHandler)
    mock_nav.calls = []
    threading.Thread(target=mock_nav.serve_forever, daemon=True).start()

    # 2. Prepare ROS 2 odom publisher node
    import rclpy
    from nav_msgs.msg import Odometry
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data

    rclpy.init()

    class _OdomPub(Node):
        def __init__(self):
            super().__init__("sdd083_odom_pub")
            self.pub = self.create_publisher(Odometry, "/odom", qos_profile_sensor_data)
            self.timer = self.create_timer(0.02, self._tick)

        def _tick(self):
            m = Odometry()
            m.header.stamp = self.get_clock().now().to_msg()
            m.header.frame_id = "odom"
            m.child_frame_id = "base_foot"
            m.pose.pose.position.x = 3.50
            m.pose.pose.position.y = -1.20
            yaw = 0.75
            m.pose.pose.orientation.z = math.sin(0.5 * yaw)
            m.pose.pose.orientation.w = math.cos(0.5 * yaw)
            m.twist.twist.linear.x = 0.45
            self.pub.publish(m)

    odom_node = _OdomPub()
    stop_spin = threading.Event()

    def _spin_odom():
        while rclpy.ok() and not stop_spin.is_set():
            rclpy.spin_once(odom_node, timeout_sec=0.05)

    threading.Thread(target=_spin_odom, daemon=True).start()

    procs: list[subprocess.Popen] = []

    def stop_proc(p: subprocess.Popen):
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=2.0)

    try:
        # 3. Start C++20 edge_core_node with embedded CoreHttpBridge on 127.0.0.1:8129
        core_bin = "/tmp/sdd083_build/install/edge_core/lib/edge_core/edge_core_node"
        sup_bin = "/tmp/sdd083_build/install/edge_core/lib/edge_core/edge_agent_supervisor"
        core_db = work / "edge_core.db"
        core_proc = subprocess.Popen(
            [
                core_bin,
                "--ros-args",
                "-p", f"db_path:={core_db}",
                "-p", "core_http_port:=8129",
                "-p", "core_http_bind:=127.0.0.1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        procs.append(core_proc)

        bridge = CoreBridgeClient("http://127.0.0.1:8129")
        core_boot_ms, core_health = _wait_health("http://127.0.0.1:8129/v1/health", timeout_s=10.0)
        # Wait for fresh odom
        for _ in range(40):
            core_health = bridge.health()
            if core_health.get("odom_fresh"):
                break
            time.sleep(0.05)
        assert core_health.get("odom_fresh"), f"edge_core odom not fresh: {core_health}"

        # AC-2: Verify CoreHttpBridge odometry + idempotent mission submit + bounds rejection + cancel
        odom_snap = bridge.odometry()
        assert abs(odom_snap["x"] - 3.50) < 1e-4 and abs(odom_snap["y"] + 1.20) < 1e-4, odom_snap
        assert abs(odom_snap["yaw"] - 0.75) < 1e-3 and abs(odom_snap["speed"] - 0.45) < 1e-4, odom_snap

        sub1 = bridge.submit_mission("sdd083-m1", [[1.0, 1.0]])
        assert sub1["accepted"] and sub1["state"] == "RUNNING", sub1
        sub_dup = bridge.submit_mission("sdd083-m1", [[1.0, 1.0]])
        assert sub_dup["accepted"] and "duplicate" in sub_dup["detail"], sub_dup
        sub_conflict = bridge.submit_mission("sdd083-m1", [[2.0, 2.0]])
        assert not sub_conflict["accepted"] and "conflict" in sub_conflict["detail"], sub_conflict
        sub_oob = bridge.submit_mission("sdd083-oob", [[999.0, 999.0]])
        assert not sub_oob["accepted"], sub_oob
        gm = bridge.get_mission("sdd083-m1")
        assert gm["found"] and gm["state"] == "RUNNING", gm
        can = bridge.cancel_mission("sdd083-m1")
        assert can["accepted"] and can["state"] == "CANCELED", can

        nodes_core_only = sorted(odom_node.get_node_names())
        core_metrics = _proc_metrics(core_proc.pid)

        # Prepare shared plugin & tool dirs
        plugins_dir = work / "plugins"
        (plugins_dir / "runtime").mkdir(parents=True)
        shutil.copytree(ROOT / "plugins" / "skills", plugins_dir / "skills")
        for f in (ROOT / "plugins").glob("*.json"):
            shutil.copy2(f, plugins_dir / f.name)
        tools_dir = ROOT / "capabilities" / "hardware-autonomy" / "tools"

        common_env = dict(os.environ)
        common_env["PYTHONPATH"] = f"{ROOT}:{ROOT / 'agent'}:{common_env.get('PYTHONPATH', '')}"
        common_env["PYTHONDONTWRITEBYTECODE"] = "1"
        common_env["EDGE_PLUGIN_DIR"] = str(plugins_dir)
        common_env["EDGE_EXTRA_PLUGIN_DIR"] = str(tools_dir)
        common_env["EDGE_CONTRACTS_DIR"] = str(ROOT / "contracts")
        common_env["EDGE_SKILLS_DIR"] = str(plugins_dir / "skills")
        common_env["EDGE_SKILL_WORKFLOWS"] = "1"
        common_env["EDGE_AGENT_BIND"] = "127.0.0.1"
        common_env["EDGE_AGENT_PORT"] = "8090"

        # ---------------------------------------------------------------------
        # MODE 3 FIRST (NATIVE EDGE KERNEL): C++20 edge_agent_supervisor (Zero ROS / Zero Python!)
        # ---------------------------------------------------------------------
        td_cpp = work / "tasks_cpp"
        p_cpp = subprocess.Popen(
            [
                sup_bin,
                "--bind", "127.0.0.1",
                "--port", "8090",
                "--core-bridge-url", "http://127.0.0.1:8129",
                "--task-dir", str(td_cpp),
                "--skills-dir", str(plugins_dir / "skills"),
                "--tools-dir", str(tools_dir),
                "--http-workers", "4",
                "--exec-workers", "2",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        boot_cpp_ms, health_cpp = _wait_health("http://127.0.0.1:8090/agent/health", timeout_s=10.0)
        assert health_cpp["engine"] == "cpp20_agent_supervisor" and health_cpp["core_bridge_ok"], health_cpp
        nodes_with_cpp_agent = sorted(odom_node.get_node_names())
        assert "edge_language_agent" not in nodes_with_cpp_agent, nodes_with_cpp_agent

        bench_cpp = _benchmark_http("http://127.0.0.1:8090")

        def run_cpp_task(tid: str, text: str) -> dict:
            code, _ = _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {"id": tid, "text": text})
            assert code == 202
            for _ in range(50):
                _, st = _http_json("GET", f"http://127.0.0.1:8090/agent/tasks?id={tid}")
                if st.get("state") in ("SUCCEEDED", "FAILED", "BLOCKED"):
                    return st
                time.sleep(0.05)
            raise TimeoutError(tid)

        # AC-3 tests on C++20 supervisor
        t_cpp_status = run_cpp_task("cpp-status", "查询当前位置")
        assert t_cpp_status["state"] == "SUCCEEDED" and abs(t_cpp_status["result"]["x"] - 3.5) < 1e-4, t_cpp_status

        t_cpp_nav = run_cpp_task("cpp-nav", "前往中心开阔广场")
        assert t_cpp_nav["state"] == "SUCCEEDED" and t_cpp_nav["provider"] == "skill/semantic_navigation@1.4.0", t_cpp_nav
        assert any(c["body"]["arguments"].get("place") == "中心开阔广场" for c in mock_nav.calls), mock_nav.calls

        t_cpp_comp = run_cpp_task("cpp-compound", "先自主探索建图再前往充电桩")
        assert t_cpp_comp["state"] == "BLOCKED" and t_cpp_comp["provider"] == "cpp20/compound_barrier", t_cpp_comp

        metrics_cpp = _proc_metrics(p_cpp.pid)
        stop_proc(p_cpp)

        # AC-3 WAL crash-recovery verification: inject interrupted RUNNING task and restart C++20 supervisor
        conn = sqlite3.connect(td_cpp / "tasks.db")
        conn.execute(
            "INSERT INTO tasks(id,text,state,detail,provider,result_json,created,updated) VALUES(?,?,?,?,?,?,?,?)",
            ("cpp-crash-rec", "查询当前位置", "RUNNING", "interrupted", "", "{}", "2026-12-04T00:00:00Z", "2026-12-04T00:00:00Z"),
        )
        conn.commit()
        conn.close()

        p_cpp2 = subprocess.Popen(
            [
                sup_bin, "--bind", "127.0.0.1", "--port", "8090",
                "--core-bridge-url", "http://127.0.0.1:8129",
                "--task-dir", str(td_cpp),
                "--skills-dir", str(plugins_dir / "skills"),
                "--tools-dir", str(tools_dir),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        _wait_health("http://127.0.0.1:8090/agent/health", timeout_s=10.0)
        for _ in range(50):
            _, rec_st = _http_json("GET", "http://127.0.0.1:8090/agent/tasks?id=cpp-crash-rec")
            if rec_st.get("state") == "SUCCEEDED":
                break
            time.sleep(0.05)
        assert rec_st["state"] == "SUCCEEDED", rec_st
        assert any(e["kind"] == "recovered" for e in rec_st.get("events", [])), rec_st
        stop_proc(p_cpp2)

        # ---------------------------------------------------------------------
        # MODE 2 (UPGRADED): Zero-rclpy Python agent/service.py via CoreHttpBridge
        # ---------------------------------------------------------------------
        td_zero = work / "tasks_py_zero"
        env_zero = dict(common_env)
        env_zero["EDGE_CORE_BRIDGE_URL"] = "http://127.0.0.1:8129"
        env_zero["EDGE_TASK_DIR"] = str(td_zero)
        p_zero = subprocess.Popen([sys.executable, "-B", str(ROOT / "agent" / "service.py")], env=env_zero, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        boot_zero_ms, health_zero = _wait_health("http://127.0.0.1:8090/agent/health", timeout_s=15.0)
        time.sleep(0.5)
        nodes_with_zero_agent = sorted(odom_node.get_node_names())
        assert "edge_language_agent" not in nodes_with_zero_agent, nodes_with_zero_agent
        bench_zero = _benchmark_http("http://127.0.0.1:8090")
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {"id": "m2-status", "text": "当前位置"})
        for _ in range(40):
            _, t_st2 = _http_json("GET", "http://127.0.0.1:8090/agent/tasks?id=m2-status")
            if t_st2.get("state") in ("SUCCEEDED", "FAILED", "BLOCKED"):
                break
            time.sleep(0.1)
        assert t_st2["state"] == "SUCCEEDED", t_st2
        metrics_zero = _proc_metrics(p_zero.pid)
        stop_proc(p_zero)

        # ---------------------------------------------------------------------
        # MODE 1 LAST (BASELINE): Legacy Python agent/service.py WITH rclpy + DDS
        # ---------------------------------------------------------------------
        td_rclpy = work / "tasks_py_rclpy"
        env_rclpy = dict(common_env)
        env_rclpy.pop("EDGE_CORE_BRIDGE_URL", None)
        env_rclpy["EDGE_TASK_DIR"] = str(td_rclpy)
        env_rclpy["EDGE_AGENT_ODOM_TOPIC"] = "/odom"
        p_rclpy = subprocess.Popen([sys.executable, "-B", str(ROOT / "agent" / "service.py")], env=env_rclpy, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        boot_rclpy_ms, health_rclpy = _wait_health("http://127.0.0.1:8090/agent/health", timeout_s=15.0)
        time.sleep(0.6)
        nodes_with_rclpy_agent = sorted(odom_node.get_node_names())
        bench_rclpy = _benchmark_http("http://127.0.0.1:8090")
        _http_json("POST", "http://127.0.0.1:8090/agent/tasks", {"id": "m1-status", "text": "当前位置"})
        for _ in range(40):
            _, t_st = _http_json("GET", "http://127.0.0.1:8090/agent/tasks?id=m1-status")
            if t_st.get("state") in ("SUCCEEDED", "FAILED", "BLOCKED"):
                break
            time.sleep(0.1)
        assert t_st["state"] == "SUCCEEDED", t_st
        metrics_rclpy = _proc_metrics(p_rclpy.pid)
        stop_proc(p_rclpy)

        summary = {
            "spec": "SDD-083",
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "ac2_core_http_bridge": {
                "boot_ms": core_boot_ms,
                "core_metrics": core_metrics,
                "odom_parity_verified": True,
                "idempotent_duplicate_verified": True,
                "conflict_and_oob_rejected": True,
                "cancel_verified": True,
                "ros_nodes_core_only": nodes_core_only,
            },
            "ac3_cpp20_agent_supervisor": {
                "status_task_state": t_cpp_status["state"],
                "skill_nav_task_state": t_cpp_nav["state"],
                "skill_nav_provider": t_cpp_nav["provider"],
                "compound_barrier_state": t_cpp_comp["state"],
                "wal_crash_recovery_verified": True,
            },
            "ac4_three_way_benchmark": {
                "python_rclpy_legacy": {
                    "boot_ms": boot_rclpy_ms,
                    **metrics_rclpy,
                    "dds_agent_node_spawned": "edge_language_agent" in nodes_with_rclpy_agent,
                    "http_bench": bench_rclpy,
                },
                "python_zero_rclpy_bridge": {
                    "boot_ms": boot_zero_ms,
                    **metrics_zero,
                    "dds_agent_node_spawned": "edge_language_agent" in nodes_with_zero_agent,
                    "http_bench": bench_zero,
                },
                "cpp20_agent_supervisor": {
                    "boot_ms": boot_cpp_ms,
                    **metrics_cpp,
                    "dds_agent_node_spawned": "edge_language_agent" in nodes_with_cpp_agent,
                    "http_bench": bench_cpp,
                },
            },
        }
        (artifact_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        stop_spin.set()
        for p in procs:
            stop_proc(p)
        mock_nav.shutdown()
        mock_nav.server_close()
        odom_node.destroy_node()
        rclpy.try_shutdown()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
