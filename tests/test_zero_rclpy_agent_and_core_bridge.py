"""Unit tests for SDD-083 AC-1: Zero-rclpy agent bridge contract, HttpCoreRobot, and bounded HTTP server."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from edge_contracts.core_bridge import CoreBridgeClient, CoreBridgeError, validate_mission_status, validate_odometry_snapshot


class _FakeCoreBridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status: int, body: dict):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        state = self.server.state
        if self.path == "/v1/health":
            return self._send(200, {"status": "ok", "node": "edge_core", "odom_fresh": state["odom_fresh"], "owner": state["owner"], "uptime_s": 12.3})
        if self.path == "/v1/odometry":
            if not state["odom_fresh"]:
                return self._send(503, {"code": "tool.odom_stale", "detail": "等待新鲜里程计"})
            return self._send(200, state["odom"])
        if self.path.startswith("/v1/missions/"):
            mid = self.path[len("/v1/missions/"):]
            row = state["missions"].get(mid)
            if not row:
                return self._send(200, {"found": False, "state": "", "detail": "mission not found", "verified_count": 0, "points": []})
            return self._send(200, {"found": True, **row})
        return self._send(404, {"code": "core.endpoint_not_found"})

    def do_POST(self):
        state = self.server.state
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        if self.path == "/v1/missions/submit":
            mid = body["mission_id"]
            wps = body["waypoints"]
            state["missions"][mid] = {
                "state": "SUCCEEDED",
                "detail": "verified",
                "verified_count": len(wps),
                "points": wps,
            }
            return self._send(200, {"accepted": True, "state": "RUNNING", "detail": "accepted"})
        if self.path.startswith("/v1/missions/") and self.path.endswith("/cancel"):
            mid = self.path[len("/v1/missions/") : -len("/cancel")]
            if mid in state["missions"]:
                state["missions"][mid]["state"] = "CANCELED"
                return self._send(200, {"accepted": True, "state": "CANCELED", "detail": "canceled"})
            return self._send(200, {"accepted": False, "state": "", "detail": "mission not found"})
        return self._send(404, {"code": "core.endpoint_not_found"})


class TestZeroRclpyAgentAndCoreBridge(unittest.TestCase):
    def setUp(self):
        self.srv = HTTPServer(("127.0.0.1", 0), _FakeCoreBridgeHandler)
        self.srv.state = {
            "odom_fresh": True,
            "owner": None,
            "odom": {
                "source": "/edge/perception/pose",
                "frame": "odom",
                "stamp_ns": 1_700_000_000_123_456_789,
                "stamp": {"sec": 1700000000, "nanosec": 123456789},
                "x": 1.25,
                "y": -0.5,
                "yaw": 0.42,
                "speed": 0.18,
            },
            "missions": {},
        }
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_ac1_core_bridge_client_contract_and_stale_rejection(self):
        cli = CoreBridgeClient(self.url)
        h = cli.health()
        self.assertEqual(h["status"], "ok")
        self.assertTrue(h["odom_fresh"])

        od = cli.odometry()
        self.assertAlmostEqual(od["x"], 1.25)
        self.assertAlmostEqual(od["yaw"], 0.42)
        self.assertEqual(od["frame"], "odom")
        self.assertNotIn("yaw_rate", od)
        self.srv.state["odom"]["yaw_rate"] = -0.27
        self.assertEqual(cli.odometry()["yaw_rate"], -0.27)
        for invalid in (None, False, float("nan"), float("inf")):
            self.assertNotIn("yaw_rate", validate_odometry_snapshot({**od, "yaw_rate": invalid}))

        sub = cli.submit_mission("op-001", [[1.0, 2.0], [3.0, 4.0]])
        self.assertTrue(sub["accepted"])
        st = cli.get_mission("op-001")
        self.assertTrue(st["found"])
        self.assertEqual(st["state"], "SUCCEEDED")
        self.assertEqual(st["verified_count"], 2)

        can = cli.cancel_mission("op-001")
        self.assertTrue(can["accepted"])
        self.assertEqual(can["state"], "CANCELED")

        self.srv.state["odom_fresh"] = False
        with self.assertRaises(CoreBridgeError) as ctx:
            cli.odometry()
        self.assertEqual(ctx.exception.code, "tool.odom_stale")

        with self.assertRaises(CoreBridgeError):
            validate_odometry_snapshot({"x": float("nan"), "y": 0.0, "yaw": 0.0, "speed": 0.0, "frame": "odom", "source": "/odom", "stamp_ns": 1})
        with self.assertRaises(CoreBridgeError):
            validate_mission_status({"found": True, "points": [[float("inf"), 0.0]]})

    def test_ac1_agent_service_imports_and_runs_without_rclpy(self):
        # Strictly forbid rclpy from ever being imported in zero-rclpy mode!
        agent_dir = str(Path(__file__).resolve().parents[1] / "agent")
        if agent_dir not in sys.path:
            sys.path.insert(0, agent_dir)
        with patch.dict(sys.modules, {"rclpy": None}):
            sys.modules.pop("agent.service", None)
            import agent.service as agent_svc

            robot = agent_svc.HttpCoreRobot(self.url)
            self.assertEqual(robot.transport_name, "http_bridge")

            # 1) status tool via HttpCoreRobot
            od = robot.run({"tool": "status", "args": {}}, "op-status", {"version": "1"})
            self.assertAlmostEqual(od["x"], 1.25)

            # 2) inspect tool via HttpCoreRobot (submit -> poll -> verify)
            step = {"tool": "inspect", "args": {"points": [[1.0, 2.0]]}, "ros_binding": "prepared"}
            first = robot.run(step, "op-inspect-1", {"version": "1"})
            self.assertIsNone(first)
            self.assertEqual(step["ros_binding"], "bound")
            done = robot.run(step, "op-inspect-1", {"version": "1"})
            self.assertEqual(done["verified_count"], 1)
            self.assertEqual(done["points"], [[1.0, 2.0]])

            # 3) BoundedThreadingHTTPServer serves /agent/health under concurrent load
            with tempfile.TemporaryDirectory() as td:
                j = agent_svc.Journal(Path(td))
                srv = agent_svc.BoundedThreadingHTTPServer(("127.0.0.1", 0), agent_svc.Handler, max_workers=4, max_pending=16)
                srv.engine_mode = "python_zero_rclpy"
                srv.transport_name = "http_bridge"
                srv.core_bridge_url = self.url
                srv.journal = j
                srv.task_db = Path(td) / "tasks.db"
                srv.registry_db = Path(td) / "reg.sqlite"
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    aport = srv.server_address[1]

                    def fetch_health(_i):
                        with urlopen(f"http://127.0.0.1:{aport}/agent/health", timeout=3.0) as r:
                            return json.loads(r.read())

                    with ThreadPoolExecutor(max_workers=8) as ex:
                        results = list(ex.map(fetch_health, range(24)))
                    self.assertEqual(len(results), 24)
                    self.assertTrue(all(r["status"] == "ok" and r["engine"] == "python_zero_rclpy" for r in results))
                finally:
                    srv.shutdown()
                    srv.server_close()
                    j.db.close()
                    j.owner.close()


if __name__ == "__main__":
    unittest.main()
