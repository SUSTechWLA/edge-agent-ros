"""SDD-073: Universal task pause/resume contract, in-flight race guard, and HIL/station coordination."""
from contextlib import closing, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "agent", ROOT / "console" / "server", ROOT):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from agent.kernel.ledger import Journal
from agent.kernel.verification import finish_step
from edge_contracts.errors import Refused
from edge_contracts.human_interaction import (
    interaction_from_agent_task,
    interaction_from_calibration,
    normalize_interaction_response,
)
from sessions_plugin import projection as session_projection


@contextmanager
def open_ledger(directory: Path):
    journal = Journal(directory)
    with closing(journal.owner), closing(journal.db):
        yield journal


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class _FakeStationHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/status":
            body = json.dumps(self.server.status).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else {}
        self.server.calls.append((self.path, body))
        if self.path == "/pause":
            self.server.status["user_paused"] = True
            self.server.status["chassis_locked"] = True
            reply = {"ok": True, "matched": True, "user_paused": True, "chassis_locked": True}
        elif self.path == "/resume":
            self.server.status["user_paused"] = False
            reply = {"ok": True, "matched": True, "user_paused": False}
        else:
            self.send_error(404)
            return
        raw = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class TaskPauseResumeKernelTests(unittest.TestCase):
    def test_ac1_pause_resume_lifecycle_idempotency_persistence_and_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with open_ledger(root) as journal:
                # 1. PLANNING -> PAUSED -> restart -> PLANNING
                task = journal.create("t-plan", "标定前雷达和相机")
                self.assertTrue(task["can_pause"])
                self.assertFalse(task["can_resume"])
                paused = journal.pause("t-plan", reason="临时离开十分钟")
                self.assertEqual(paused["state"], "PAUSED")
                self.assertFalse(paused["can_pause"])
                self.assertTrue(paused["can_resume"])
                self.assertEqual(paused["paused_from_state"], "PLANNING")
                self.assertEqual(paused["pause_reason"], "临时离开十分钟")
                self.assertEqual(paused["resume_state"], "PLANNING")
                self.assertIsNone(journal.due(planning=True))
                self.assertIsNone(journal.due(planning=False))

                # Idempotent double pause must not duplicate paused events or overwrite metadata.
                ev_before = len(journal.event_page("t-plan")[0])
                paused_again = journal.pause("t-plan", reason="第二次点击")
                self.assertEqual(paused_again["state"], "PAUSED")
                self.assertEqual(paused_again["paused_from_state"], "PLANNING")
                self.assertEqual(paused_again["pause_reason"], "临时离开十分钟")
                self.assertEqual(len(journal.event_page("t-plan")[0]), ev_before)

            # Reopen across process restart: must stay PAUSED and out of worker queue.
            with open_ledger(root) as journal:
                reloaded = journal.get("t-plan")
                self.assertEqual(reloaded["state"], "PAUSED")
                self.assertTrue(reloaded["can_resume"])
                self.assertEqual(reloaded["resume_state"], "PLANNING")
                self.assertIsNone(journal.due(planning=True))

                resumed = journal.resume("t-plan")
                self.assertEqual(resumed["state"], "PLANNING")
                self.assertTrue(resumed["can_pause"])
                self.assertFalse(resumed["can_resume"])
                self.assertEqual(journal.due(planning=True)["id"], "t-plan")
                self.assertEqual(
                    [e["kind"] for e in journal.event_page("t-plan")[0]],
                    ["accepted", "paused", "resumed"],
                )
                with self.assertRaises(Refused):
                    journal.resume("t-plan")

                # 2. Calibration-style retryable BLOCKED -> PAUSED -> resumes directly into PLANNING.
                cal = journal.create("t-cal", "帮我标定当前传感器")
                cal["steps"] = [{
                    "tool": "adjust_calibration_board",
                    "version": "1",
                    "args": {},
                    "status": "SUCCEEDED",
                    "operation_id": "t-cal/step/1",
                    "feedback": {"goal": {"tool": "verify_sensor_extrinsics", "field": "verified", "equals": True}},
                    "verification": {"required": False},
                }]
                cal["cursor"] = 1
                journal.save(cal, "BLOCKED", "等待人工补姿", kind="blocked", op="t-cal/step/1")
                self.assertTrue(journal.get("t-cal")["can_retry"])
                cal_paused = journal.pause("t-cal")
                self.assertEqual(cal_paused["state"], "PAUSED")
                self.assertEqual(cal_paused["resume_state"], "PLANNING")
                self.assertFalse(cal_paused["can_retry"])
                cal_resumed = journal.resume("t-cal")
                self.assertEqual(cal_resumed["state"], "PLANNING")

                # 3. RECOVERY_REQUIRED preserves safety reconciliation across pause/resume.
                rec = journal.create("t-rec", "导航测试")
                rec["steps"] = [{"tool": "status", "status": "RUNNING", "operation_id": "t-rec/step/1"}]
                journal.save(rec, "RECOVERY_REQUIRED", "等待对账", kind="retry_exhausted", op="t-rec/step/1")
                self.assertTrue(journal.get("t-rec")["can_retry"])
                rec_paused = journal.pause("t-rec")
                self.assertEqual(rec_paused["resume_state"], "RECOVERY_REQUIRED")
                rec_resumed = journal.resume("t-rec")
                self.assertEqual(rec_resumed["state"], "RECOVERY_REQUIRED")
                self.assertTrue(rec_resumed["can_retry"])

                # 4. Terminal task cannot be paused.
                done = journal.create("t-done", "status")
                journal.save(done, "SUCCEEDED", "ok", kind="verified")
                self.assertFalse(journal.get("t-done")["can_pause"])
                with self.assertRaises(Refused):
                    journal.pause("t-done")

    def test_ac2_inflight_worker_completion_preserves_progress_without_leaving_paused(self):
        with tempfile.TemporaryDirectory() as tmp, open_ledger(Path(tmp)) as journal:
            # Planning worker in flight when user pauses -> planned steps saved, task stays PAUSED.
            t1 = journal.create("t-race-plan", "两步巡检")
            worker_copy = journal.due(planning=True)
            self.assertEqual(worker_copy["id"], "t-race-plan")
            journal.pause("t-race-plan", reason="先处理别的事")
            worker_copy["provider"] = "local"
            worker_copy["steps"] = [
                {"tool": "status", "version": "1", "args": {}, "status": "PENDING", "verification": {"required": False}},
                {"tool": "status", "version": "1", "args": {}, "status": "PENDING", "verification": {"required": False}},
            ]
            journal.save(worker_copy, "RUNNING", "已验证计划", kind="planned")
            held = journal.get("t-race-plan")
            self.assertEqual(held["state"], "PAUSED")
            self.assertEqual(len(held["steps"]), 2)
            self.assertEqual(held["resume_state"], "RUNNING")
            self.assertIsNone(journal.due(planning=False))

            # Resume -> step 1 executes -> user pauses mid-step -> finish_step preserves cursor=1 & stays PAUSED.
            resumed = journal.resume("t-race-plan")
            self.assertEqual(resumed["state"], "RUNNING")
            exec_copy = journal.due(planning=False)
            self.assertEqual(exec_copy["cursor"], 0)
            journal.pause("t-race-plan")
            finish_step(journal, exec_copy, exec_copy["steps"][0], "t-race-plan/step/1", {"x": 1.0})
            after_step1 = journal.get("t-race-plan")
            self.assertEqual(after_step1["state"], "PAUSED")
            self.assertEqual(after_step1["cursor"], 1)
            self.assertEqual(after_step1["steps"][0]["status"], "SUCCEEDED")
            self.assertEqual(after_step1["steps"][0]["evidence"], {"x": 1.0})
            self.assertEqual(after_step1["resume_state"], "RUNNING")
            self.assertIsNone(journal.due(planning=False))

            # Resume -> picks up step 2 directly without re-running step 1.
            journal.resume("t-race-plan")
            step2_copy = journal.due(planning=False)
            self.assertEqual(step2_copy["cursor"], 1)

            # Final step succeeding while paused commits true terminal SUCCEEDED honestly.
            journal.pause("t-race-plan")
            finish_step(journal, step2_copy, step2_copy["steps"][1], "t-race-plan/step/2", {"x": 2.0})
            self.assertEqual(journal.get("t-race-plan")["state"], "SUCCEEDED")

    @staticmethod
    def _load_handlers():
        """Load real Console Handler and Agent Handler even when rclpy is absent on host."""
        stubs = {}
        if "rclpy" not in sys.modules:
            try:
                import rclpy  # noqa: F401
            except ModuleNotFoundError:
                fake_rclpy = types.ModuleType("rclpy")
                fake_rclpy.init = lambda: None
                fake_rclpy.spin = lambda node: None
                fake_rclpy.try_shutdown = lambda: None
                fake_rclpy.ok = lambda: True
                fake_exec = types.ModuleType("rclpy.executors")
                fake_exec.ExternalShutdownException = type("ExternalShutdownException", (Exception,), {})
                fake_node = types.ModuleType("rclpy.node")
                fake_node.Node = type("Node", (), {"__init__": lambda self, *a, **k: None})
                fake_qos = types.ModuleType("rclpy.qos")
                fake_qos.qos_profile_sensor_data = object()
                fake_nav = types.ModuleType("nav_msgs")
                fake_nav_msg = types.ModuleType("nav_msgs.msg")
                fake_nav_msg.Odometry = object
                fake_geom = types.ModuleType("geometry_msgs")
                fake_geom_msg = types.ModuleType("geometry_msgs.msg")
                fake_geom_msg.Point = object
                fake_ei = types.ModuleType("edge_interfaces")
                fake_ei_srv = types.ModuleType("edge_interfaces.srv")
                fake_ei_srv.GetMission = object
                fake_ei_srv.SubmitMission = object
                fake_obs = types.ModuleType("observer")
                fake_obs.Observer = object
                stubs = {
                    "rclpy": fake_rclpy,
                    "rclpy.executors": fake_exec,
                    "rclpy.node": fake_node,
                    "rclpy.qos": fake_qos,
                    "nav_msgs": fake_nav,
                    "nav_msgs.msg": fake_nav_msg,
                    "geometry_msgs": fake_geom,
                    "geometry_msgs.msg": fake_geom_msg,
                    "edge_interfaces": fake_ei,
                    "edge_interfaces.srv": fake_ei_srv,
                    "observer": fake_obs,
                }
        with patch.dict(sys.modules, stubs):
            c_spec = importlib.util.spec_from_file_location("_test_pause_console_main", ROOT / "console" / "server" / "main.py")
            c_mod = importlib.util.module_from_spec(c_spec)
            c_spec.loader.exec_module(c_mod)
            a_spec = importlib.util.spec_from_file_location("_test_pause_agent_service", ROOT / "agent" / "service.py")
            a_mod = importlib.util.module_from_spec(a_spec)
            a_spec.loader.exec_module(a_mod)
        return c_mod.Handler, a_mod.Handler

    def test_ac3_ac4_console_http_proxy_station_hil_and_session_projection(self):
        from history import History
        from interaction_hub import InteractionHub
        from task_data import AgentFacts

        ConsoleHandler, AgentHandler = self._load_handlers()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with open_ledger(root / "agent") as journal:
                task = journal.create("cal-live-1", "请帮我标定当前传感器")
                task["steps"] = [{
                    "tool": "adjust_calibration_board",
                    "version": "1",
                    "args": {},
                    "status": "SUCCEEDED",
                    "operation_id": "cal-live-1/step/1",
                    "feedback": {"goal": {"tool": "verify_sensor_extrinsics", "field": "verified", "equals": True}},
                    "verification": {"required": False},
                }]
                task["cursor"] = 1
                journal.save(task, "BLOCKED", "等待现场配合", kind="blocked", op="cal-live-1/step/1")

                agent_srv = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
                agent_srv.journal = journal
                agent_srv.task_db = root / "agent" / "tasks.db"
                agent_srv.registry_db = root / "agent" / "module-events.sqlite"

                station_srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeStationHandler)
                station_srv.calls = []
                station_srv.status = {
                    "robot_id": "lingao",
                    "environment": "hardware",
                    "state": "PAUSED_FOR_OPERATOR",
                    "phase": "PAUSED_FOR_OPERATOR",
                    "message": "等待人工补姿",
                    "task_id": "cal-live-1",
                    "samples": 1,
                    "chassis_locked": True,
                    "user_paused": False,
                    "method": {"geometry_type": "four_holes", "min_fit": 3, "min_holdout": 2},
                    "capture_feedback": {"condition": "operator_angle_needed", "guidance": "偏转 15 度"},
                }

                with closing(History(root / "history.db")) as history:
                    hub = InteractionHub()

                    with serving(agent_srv) as agent_url, serving(station_srv) as station_url:
                        env = {
                            "EDGE_AGENT_URL": agent_url,
                            "EDGE_CALIBRATION_URL": station_url,
                            "EDGE_CONSOLE_OBSERVE_ONLY": "0",
                        }
                        with patch.dict(os.environ, env):
                            observer = SimpleNamespace(
                                robot_id="lingao",
                                environment="hardware",
                                facts=AgentFacts(agent_url),
                                history=history,
                                interactions=hub,
                            )
                            console_srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(ConsoleHandler, observer=observer))
                            with serving(console_srv) as console_url:
                                # Before pause: HIL projects calibration assist request.
                                with urlopen(console_url + "/api/interactions?include_station=1", timeout=3) as resp:
                                    before_hil = json.load(resp)
                                self.assertEqual(len(before_hil["pending"]), 1)

                                # Pause via Console /agent/pause -> pauses Agent + notifies station + silences HIL.
                                req = Request(
                                    console_url + "/agent/pause",
                                    data=json.dumps({"id": "cal-live-1", "reason": "临时开会"}).encode("utf-8"),
                                    headers={"Content-Type": "application/json", "Origin": console_url},
                                    method="POST",
                                )
                                with urlopen(req, timeout=3) as resp:
                                    self.assertEqual(resp.status, 202)
                                    paused = json.load(resp)
                                self.assertEqual(paused["state"], "PAUSED")
                                self.assertTrue(paused["can_resume"])
                                self.assertEqual(station_srv.calls[-1][0], "/pause")
                                self.assertEqual(station_srv.calls[-1][1]["task_id"], "cal-live-1")

                                with urlopen(console_url + "/api/interactions?include_station=1", timeout=3) as resp:
                                    after_hil = json.load(resp)
                                self.assertEqual(after_hil["pending"], [])
                                self.assertIsNone(interaction_from_calibration(station_srv.status))
                                self.assertIsNone(interaction_from_agent_task(paused))

                                # Cross-origin and observe-only are rejected with 403.
                                bad_origin = Request(
                                    console_url + "/agent/resume",
                                    data=json.dumps({"id": "cal-live-1"}).encode("utf-8"),
                                    headers={"Content-Type": "application/json", "Origin": "http://evil.invalid"},
                                    method="POST",
                                )
                                with self.assertRaises(HTTPError) as err:
                                    urlopen(bad_origin, timeout=3)
                                self.assertEqual(err.exception.code, 403)
                                with patch.dict(os.environ, {"EDGE_CONSOLE_OBSERVE_ONLY": "1"}):
                                    ro_req = Request(
                                        console_url + "/agent/resume",
                                        data=json.dumps({"id": "cal-live-1"}).encode("utf-8"),
                                        headers={"Content-Type": "application/json", "Origin": console_url},
                                        method="POST",
                                    )
                                    with self.assertRaises(HTTPError) as err:
                                        urlopen(ro_req, timeout=3)
                                    self.assertEqual(err.exception.code, 403)

                                # Resume via Console /agent/resume -> resumes Agent + clears station user_paused.
                                resume_req = Request(
                                    console_url + "/agent/resume",
                                    data=json.dumps({"id": "cal-live-1"}).encode("utf-8"),
                                    headers={"Content-Type": "application/json", "Origin": console_url},
                                    method="POST",
                                )
                                with urlopen(resume_req, timeout=3) as resp:
                                    self.assertEqual(resp.status, 202)
                                    resumed = json.load(resp)
                                self.assertEqual(resumed["state"], "PLANNING")
                                self.assertEqual(station_srv.calls[-1][0], "/resume")

                                # Pause via HIL route="agent_pause"
                                hil_pause = Request(
                                    console_url + "/api/interactions/respond",
                                    data=json.dumps({
                                        "request_id": "cal-assist:cal-live-1:pause",
                                        "route": "agent_pause",
                                        "option_id": "pause_task",
                                        "context": {"task_id": "cal-live-1"},
                                    }).encode("utf-8"),
                                    headers={"Content-Type": "application/json", "Origin": console_url},
                                    method="POST",
                                )
                                with urlopen(hil_pause, timeout=3) as resp:
                                    hil_res = json.load(resp)
                                self.assertTrue(hil_res["ok"])
                                self.assertEqual(hil_res["task"]["state"], "PAUSED")

                                # Verify contract response validation accepts agent_pause route.
                                norm = normalize_interaction_response({
                                    "request_id": "cal-assist:cal-live-1:pause",
                                    "route": "agent_pause",
                                    "option_id": "pause_task",
                                    "context": {"task_id": "cal-live-1"},
                                })
                                self.assertEqual(norm["route"], "agent_pause")

                                # Verify sessions_plugin projection formats PAUSED and agent.paused/agent.resumed cleanly.
                                self.assertEqual(session_projection.STATE_NAMES["PAUSED"], "已暂停")
                                self.assertIn("agent.paused", session_projection.IMPORTANT)
                                self.assertIn("agent.resumed", session_projection.IMPORTANT)
                                self.assertIn("手动暂停", session_projection.description({
                                    "kind": "agent.paused", "data": {}, "detail": "paused",
                                }))


if __name__ == "__main__":
    unittest.main()
