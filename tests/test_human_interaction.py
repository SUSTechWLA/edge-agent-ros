"""SDD-072 tests: pure-stdlib HIL contract, InteractionHub lifecycle, ROS bridge, and Console HTTP APIs."""
from __future__ import annotations

from functools import partial
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "console" / "server"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from edge_contracts.human_interaction import (
    InteractionValidationError,
    ROS_REQUEST_TOPIC,
    ROS_RESPONSE_TOPIC,
    SCHEMA_VERSION,
    interaction_from_agent_task,
    interaction_from_calibration,
    interaction_from_exploration,
    interaction_summary,
    normalize_interaction_request,
    normalize_interaction_response,
    sort_interactions,
)
from interaction_hub import (
    InteractionConflictError,
    InteractionHub,
    InteractionNotFoundError,
)


class _FakeRosMsg:
    def __init__(self, data=""):
        self.data = data


class _FakeRosPub:
    def __init__(self):
        self.published = []

    def publish(self, msg):
        self.published.append(msg.data)


class _FakeObserver:
    def __init__(self):
        self.environment = "hardware"
        self.robot_id = "lingao-rover"
        self.history = None
        self.events = []
        self.subscriptions = {}
        self.publishers = {}
        self.interactions = InteractionHub(self, ros_enabled=False)

    def snapshot(self):
        return {
            "mode": "live",
            "now": 1700000000.0,
            "session_id": "sess-1",
            "cursor": len(self.events),
            "earliest_cursor": 0,
            "environment": self.environment,
            "robot_id": self.robot_id,
            "sources": {},
            "extra_sources": {},
            "missions": [],
            "trail": [],
            "trail_frame": None,
            "active_operation": None,
        }

    def event(self, kind, source, detail, level="info", **kwargs):
        self.events.append({
            "kind": kind,
            "source": source,
            "detail": detail,
            "level": level,
            **kwargs,
        })
        return len(self.events)

    def create_subscription(self, msg_cls, topic, cb, depth):
        self.subscriptions[topic] = (msg_cls, cb, depth)
        return (topic, cb)

    def create_publisher(self, msg_cls, topic, depth):
        pub = _FakeRosPub()
        self.publishers[topic] = pub
        return pub


def _load_console_main_handler():
    """Import console/server/main.py Handler cleanly even on environments without rclpy."""
    fake_rclpy = types.ModuleType("rclpy")
    fake_rclpy.init = lambda: None
    fake_rclpy.spin = lambda node: None
    fake_rclpy.try_shutdown = lambda: None
    fake_observer = types.ModuleType("observer")
    fake_observer.Observer = _FakeObserver

    spec = importlib.util.spec_from_file_location("_test_console_main", SERVER_DIR / "main.py")
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"rclpy": fake_rclpy, "observer": fake_observer}):
        spec.loader.exec_module(mod)
    return mod.Handler


class HumanInteractionContractTests(unittest.TestCase):
    def test_normalize_request_and_response_all_kinds(self):
        for kind, expected_hint in [
            ("physical_action", "none"),
            ("confirm", "safety_check"),
            ("choice", "choice_branch"),
            ("text_answer", "question"),
            ("form_input", "board_geometry"),
        ]:
            req = normalize_interaction_request(
                {
                    "request_id": f"req-{kind}",
                    "kind": kind,
                    "urgency": "blocking",
                    "title": f"测试 {kind}",
                    "steps": ["第一步", "第二步"],
                    "options": [{"id": "ok", "label": "确认", "style": "primary"}],
                    "context": {"task_id": "task-1", "trace_id": "trace-1", "operation_id": "op-1"},
                },
                now_s=1000.0,
            )
            self.assertEqual(req["schema_version"], SCHEMA_VERSION)
            self.assertEqual(req["visual_hint"], expected_hint)
            self.assertEqual(req["context"]["task_id"], "task-1")
            if kind == "text_answer":
                self.assertTrue(req["allow_free_text"])

        choice_req = normalize_interaction_request(
            {
                "request_id": "choice-1",
                "kind": "choice",
                "title": "请选择绕行路线",
                "options": [
                    {"id": "left", "label": "从左侧绕行", "style": "primary"},
                    {"id": "right", "label": "从右侧绕行", "style": "secondary"},
                ],
                "allow_free_text": True,
            },
            now_s=1000.0,
        )
        resp = normalize_interaction_response(
            {"request_id": "choice-1", "option_id": "left", "text": "左侧更宽敞"},
            request=choice_req,
            now_s=1005.0,
        )
        self.assertEqual(resp["option_id"], "left")
        self.assertEqual(resp["option_label"], "从左侧绕行")
        self.assertEqual(resp["text"], "左侧更宽敞")
        self.assertEqual(resp["responded_at"], 1005.0)

    def test_validation_rejects_bad_schema_kind_and_option(self):
        with self.assertRaises(InteractionValidationError) as ctx:
            normalize_interaction_request({"schema_version": 99, "request_id": "r1", "title": "x"})
        self.assertEqual(ctx.exception.code, "interaction.unsupported_schema")

        with self.assertRaises(InteractionValidationError):
            normalize_interaction_request({"request_id": "r1", "kind": "invalid", "title": "x"})

        with self.assertRaises(InteractionValidationError):
            normalize_interaction_request({"request_id": "bad id with spaces", "title": "x"})

        req = normalize_interaction_request(
            {
                "request_id": "r-strict",
                "kind": "confirm",
                "title": "确认",
                "options": [{"id": "yes", "label": "是"}],
                "allow_free_text": False,
            }
        )
        with self.assertRaises(InteractionValidationError) as ctx2:
            normalize_interaction_response({"request_id": "r-strict", "option_id": "unknown"}, request=req)
        self.assertEqual(ctx2.exception.code, "interaction.invalid_option")

        with self.assertRaises(InteractionValidationError) as ctx3:
            normalize_interaction_response({"request_id": "r-strict", "text": "free text"}, request=req)
        self.assertEqual(ctx3.exception.code, "interaction.text_not_allowed")

    def test_calibration_adapters_cover_zone_clear_board_geometry_and_tilts(self):
        # 1. Idle verified -> None
        self.assertIsNone(interaction_from_calibration({"state": "VERIFIED", "message": "done"}))

        # 2. Zone clear safety prompt
        zc = interaction_from_calibration({
            "state": "PAUSED_FOR_OPERATOR",
            "phase": "PAUSED_FOR_OPERATOR",
            "task_id": "cal-1",
            "chassis_locked": True,
            "operator_zone_clear_required": True,
            "method": {"geometry_type": "four_holes"},
            "message": "请退出车辆运动区域",
        })
        self.assertEqual(zc["urgency"], "safety")
        self.assertEqual(zc["visual_hint"], "zone_clear")
        self.assertEqual(zc["route"], "calibration_zone_clear")
        self.assertEqual(zc["context"]["task_id"], "cal-1")

        # 3. Standstill unverified safety fault
        fault = interaction_from_calibration({
            "state": "PAUSED_FOR_OPERATOR",
            "task_id": "cal-2",
            "fault_kind": "standstill_unverified",
            "message": "未证实停车",
        })
        self.assertEqual(fault["urgency"], "safety")
        self.assertEqual(fault["visual_hint"], "safety_check")

        # 4. Unconfirmed board geometry
        geom = interaction_from_calibration({
            "state": "CALIBRATING",
            "task_id": "cal-3",
            "method": {"geometry_type": "four_holes"},
            "board_geometry": {"profile_sha256": "abcdef1234567890", "confirmed": False},
        })
        self.assertEqual(geom["kind"], "form_input")
        self.assertEqual(geom["visual_hint"], "board_geometry")
        self.assertEqual(geom["route"], "calibration_board_form")

        # 5. Board deficit tilt directions
        for code, hint in [
            ("pitch_toward_robot", "tilt_pitch_toward"),
            ("pitch_away_from_robot", "tilt_pitch_away"),
            ("yaw_left_toward_robot", "tilt_yaw_left"),
            ("yaw_right_toward_robot", "tilt_yaw_right"),
            ("roll_left", "tilt_roll_left"),
            ("bottom", "board_bottom"),
        ]:
            req = interaction_from_calibration({
                "state": "PAUSED_FOR_OPERATOR",
                "phase": "PAUSED_FOR_OPERATOR",
                "task_id": "cal-4",
                "chassis_locked": True,
                "samples": 3,
                "method": {"geometry_type": "four_holes", "min_fit": 3, "min_holdout": 2},
                "board_geometry": {"profile_sha256": "abc", "confirmed": True},
                "capture_feedback": {
                    "board_deficit": {
                        "code": code,
                        "target_tilt_deg": 15.0,
                        "reference_direction": "测试方向",
                        "hold_condition": "保持四码四孔可见",
                        "instruction": "请倾斜标定板",
                    }
                },
            })
            self.assertEqual(req["visual_hint"], hint, code)
            self.assertEqual(req["visual_meta"]["target_tilt_deg"], 15.0)
            self.assertEqual(req["route"], "calibration_resume")
            self.assertIn("15°", req["title"])

        # 6. SDD-059 AC-39: operator_deficit key + WAITING_FOR_TILT stays steady even if operator_zone_clear_required=True
        steady = interaction_from_calibration({
            "state": "CALIBRATING",
            "phase": "WAITING_FOR_TILT",
            "task_id": "cal-ac39",
            "chassis_locked": True,
            "operator_zone_clear_required": True,
            "samples": 2,
            "method": {"geometry_type": "four_holes", "min_fit": 3, "min_holdout": 2},
            "board_geometry": {"profile_sha256": "abc", "confirmed": True},
            "capture_feedback": {
                "condition": "waiting_for_board_tilt",
                "operator_deficit": {
                    "code": "yaw_right_toward_robot",
                    "target_tilt_deg": 15.0,
                    "reference_direction": "将板右侧边缘向车头方向偏转",
                    "hold_condition": "保持四个角码和四个孔可见",
                    "instruction": "车辆已停稳并锁止。请将板右侧边缘向车头方向偏转约 15°。",
                },
            },
        })
        self.assertIsNotNone(steady)
        self.assertEqual(steady["request_id"], "cal-assist:cal-ac39:yaw_right_toward_robot")
        self.assertEqual(steady["visual_hint"], "tilt_yaw_right")
        self.assertEqual(steady["route"], "calibration_resume")
        self.assertEqual(steady["visual_meta"]["target_tilt_deg"], 15.0)
        self.assertIn("15°", steady["title"])

    def test_agent_and_exploration_adapters_and_priority_sort(self):
        self.assertIsNone(interaction_from_agent_task({"id": "t1", "state": "SUCCEEDED"}))
        blocked = interaction_from_agent_task({
            "id": "t-blocked",
            "state": "BLOCKED",
            "text": "前往实验室门口",
            "trace_id": "tr-9",
            "can_retry": True,
            "steps": [{"status": "blocked", "operation_id": "op-9", "detail": "走廊被纸箱挡住"}],
        })
        self.assertEqual(blocked["kind"], "text_answer")
        self.assertTrue(blocked["allow_free_text"])
        self.assertEqual(blocked["options"][0]["route"], "agent_retry")
        self.assertEqual(blocked["context"]["operation_id"], "op-9")

        explicit = interaction_from_agent_task({
            "id": "t-ask",
            "state": "RUNNING",
            "human_request": {
                "kind": "choice",
                "urgency": "action_needed",
                "title": "发现两扇门，请确认要进哪一扇？",
                "options": [
                    {"id": "door_a", "label": "左侧玻璃门", "style": "primary"},
                    {"id": "door_b", "label": "右侧木门", "style": "secondary"},
                ],
                "allow_free_text": True,
            },
        })
        self.assertEqual(explicit["kind"], "choice")
        self.assertEqual(explicit["context"]["task_id"], "t-ask")

        expl = interaction_from_exploration({
            "task_id": "exp-1",
            "anomalies": [
                {"anomaly_id": "an-done", "resolved": True},
                {"anomaly_id": "an-1", "title": "窄门受阻", "reason": "净宽不足 0.55m"},
            ],
        })
        self.assertEqual(len(expl), 1)
        self.assertEqual(expl[0]["route"], "exploration_intervene")
        self.assertEqual([o["id"] for o in expl[0]["options"]], ["retry", "skip"])

        ordered = sort_interactions([explicit, blocked, {**expl[0], "urgency": "safety"}])
        self.assertEqual([i["urgency"] for i in ordered], ["safety", "blocking", "action_needed"])
        summary = interaction_summary(ordered)
        self.assertEqual(summary["pending_count"], 3)
        self.assertEqual(summary["highest_urgency"], "safety")


class InteractionHubLifecycleTests(unittest.TestCase):
    def test_hub_enqueue_respond_conflict_expiry_and_ros_bridge(self):
        obs = _FakeObserver()
        fake_std_msgs = types.ModuleType("std_msgs")
        fake_std_msgs_msg = types.ModuleType("std_msgs.msg")
        fake_std_msgs_msg.String = _FakeRosMsg
        with mock.patch.dict(sys.modules, {"std_msgs": fake_std_msgs, "std_msgs.msg": fake_std_msgs_msg}):
            hub = InteractionHub(obs, ros_enabled=True)

        self.assertIn(ROS_REQUEST_TOPIC, obs.subscriptions)
        self.assertIn(ROS_RESPONSE_TOPIC, obs.publishers)

        # Enqueue via ROS callback
        _, ros_cb, _ = obs.subscriptions[ROS_REQUEST_TOPIC]
        ros_cb(_FakeRosMsg(json.dumps({
            "request_id": "ros-ask-1",
            "source": "planner",
            "kind": "choice",
            "urgency": "blocking",
            "title": "前方有临时围栏，请选绕行策略",
            "options": [
                {"id": "detour", "label": "绕行北侧走廊", "style": "primary"},
                {"id": "wait", "label": "原地等待", "style": "secondary"},
            ],
            "context": {"task_id": "task-42"},
            "ttl_s": 60,
        })))
        self.assertEqual(hub.summary()["pending_count"], 1)
        self.assertEqual(obs.events[-1]["kind"], "human.interaction.requested")

        # Idempotent refresh keeps count = 1
        req, created = hub.enqueue({
            "request_id": "ros-ask-1",
            "source": "planner",
            "kind": "choice",
            "urgency": "blocking",
            "title": "前方有临时围栏，请选绕行策略",
            "options": [
                {"id": "detour", "label": "绕行北侧走廊", "style": "primary"},
                {"id": "wait", "label": "原地等待", "style": "secondary"},
            ],
        })
        self.assertFalse(created)
        self.assertEqual(req["request_id"], "ros-ask-1")

        # Respond resolves, publishes ROS response, logs audit event
        record = hub.respond({"request_id": "ros-ask-1", "option_id": "detour"})
        self.assertEqual(record["status"], "resolved")
        self.assertEqual(hub.summary()["pending_count"], 0)
        self.assertEqual(len(obs.publishers[ROS_RESPONSE_TOPIC].published), 1)
        published_resp = json.loads(obs.publishers[ROS_RESPONSE_TOPIC].published[0])
        self.assertEqual(published_resp["option_id"], "detour")
        self.assertEqual(obs.events[-1]["kind"], "human.interaction.responded")

        # Second response raises conflict (409)
        with self.assertRaises(InteractionConflictError):
            hub.respond({"request_id": "ros-ask-1", "option_id": "wait"})

        # Unknown request raises not found (404)
        with self.assertRaises(InteractionNotFoundError):
            hub.respond({"request_id": "missing-id", "option_id": "x"})

        # TTL expiration moves pending -> expired
        hub.enqueue({"request_id": "expiring-1", "title": "短暂提示", "ttl_s": 5}, now_s=2000.0)
        state_before = hub.list_state(now_s=2002.0, request_id="expiring-1")
        self.assertEqual(state_before["match"]["status"], "pending")
        state_after = hub.list_state(now_s=2010.0, request_id="expiring-1")
        self.assertEqual(state_after["summary"]["pending_count"], 0)
        self.assertEqual(state_after["match"]["status"], "expired")

        # ROS cancel retracts pending request
        hub.enqueue({"request_id": "cancel-me", "title": "即将撤销"})
        ros_cb(_FakeRosMsg(json.dumps({"action": "cancel", "request_id": "cancel-me", "reason": "auto_cleared"})))
        self.assertEqual(hub.summary()["pending_count"], 0)


class ConsoleHttpInteractionTests(unittest.TestCase):
    def setUp(self):
        self.upstream_calls = []

        calls = self.upstream_calls

        class StubUpstream(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                calls.append(("GET", self.path, None))
                if self.path.startswith("/agent/tasks"):
                    payload = {"id": "task-cal-1", "state": "BLOCKED", "can_retry": True}
                else:
                    payload = {
                        "state": "PAUSED_FOR_OPERATOR",
                        "phase": "PAUSED_FOR_OPERATOR",
                        "robot_id": "lingao-rover",
                        "environment": "hardware",
                        "task_id": "task-cal-1",
                        "operator_zone_clear_required": True,
                        "chassis_locked": True,
                        "message": "请退出车辆运动区域",
                    }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n)) if n else {}
                calls.append(("POST", self.path, body))
                payload = {"ok": True, "id": body.get("id") or body.get("task_id") or "new-1", "state": "RUNNING"}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), StubUpstream)
        self.upstream_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.upstream_thread.start()
        self.upstream_url = f"http://127.0.0.1:{self.upstream.server_port}"

        self.observer = _FakeObserver()
        handler_cls = _load_console_main_handler()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(handler_cls, observer=self.observer))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            hdrs = dict(headers or {})
            raw = None
            if body is not None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
                hdrs["Content-Length"] = str(len(raw))
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = json.loads(resp.read())
            return resp.status, data
        finally:
            conn.close()

    def test_http_state_enqueue_respond_guards_and_dispatch(self):
        env = {
            "EDGE_CONSOLE_OBSERVE_ONLY": "0",
            "EDGE_AGENT_URL": self.upstream_url,
            "EDGE_CALIBRATION_URL": self.upstream_url,
        }
        with mock.patch.dict(os.environ, env, clear=False):
            # 1. Idle /api/state reports pending_count = 0
            st, state = self._req("GET", "/api/state")
            self.assertEqual(st, 200)
            self.assertEqual(state["interactions"]["pending_count"], 0)

            # 2. Cross-origin POST rejected (403)
            st, _ = self._req(
                "POST",
                "/api/interactions/request",
                {"request_id": "x1", "title": "hi"},
                headers={"Origin": "http://evil.example"},
            )
            self.assertEqual(st, 403)

            # 3. Enqueue valid universal text_answer request
            st, created = self._req("POST", "/api/interactions/request", {
                "request_id": "agent-q-1",
                "source": "agent",
                "source_label": "智能规划",
                "kind": "text_answer",
                "urgency": "blocking",
                "title": "前方会议室门已关闭，请告知下一步方案",
                "summary": "机器人在门口停留，无法自动开门。",
                "options": [
                    {"id": "wait_5m", "label": "等待 5 分钟再试", "style": "secondary"},
                    {"id": "return_base", "label": "返回充电点", "style": "primary"},
                ],
                "allow_free_text": True,
                "context": {"task_id": "task-door-1"},
            })
            self.assertEqual(st, 201)
            self.assertTrue(created["ok"])

            # 4. /api/state reflects pending_count = 1
            st, state2 = self._req("GET", "/api/state")
            self.assertEqual(state2["interactions"]["pending_count"], 1)
            self.assertEqual(state2["interactions"]["top_id"], "agent-q-1")

            # 5. GET /api/interactions?include_station=1 merges station zone_clear + hub item
            st, listed = self._req("GET", "/api/interactions?include_station=1")
            self.assertEqual(st, 200)
            ids = [p["request_id"] for p in listed["pending"]]
            self.assertIn("agent-q-1", ids)
            self.assertIn("cal-zone-clear:task-cal-1", ids)
            # Safety zone clear sorts ahead of blocking
            self.assertEqual(listed["pending"][0]["urgency"], "safety")

            # 6. Respond with free-text answer resolves agent-q-1
            st, resp_data = self._req("POST", "/api/interactions/respond", {
                "request_id": "agent-q-1",
                "text": "请改去隔壁茶水间巡检",
            })
            self.assertEqual(st, 200)
            self.assertEqual(resp_data["resolution"]["response"]["text"], "请改去隔壁茶水间巡检")

            # 7. Query by request_id returns resolved answer for polling Agent tool
            st, polled = self._req("GET", "/api/interactions?request_id=agent-q-1")
            self.assertEqual(st, 200)
            self.assertEqual(polled["match"]["status"], "resolved")
            self.assertEqual(polled["match"]["response"]["text"], "请改去隔壁茶水间巡检")

            # 8. Dispatch calibration_zone_clear hits station /zone-clear + agent /agent/retry
            st, zc_res = self._req("POST", "/api/interactions/respond", {
                "request_id": "cal-zone-clear:task-cal-1",
                "route": "calibration_zone_clear",
                "option_id": "confirm_zone_clear",
                "context": {"task_id": "task-cal-1"},
            })
            self.assertEqual(st, 200)
            post_paths = [p for m, p, _ in self.upstream_calls if m == "POST"]
            self.assertIn("/zone-clear", post_paths)
            self.assertIn("/agent/retry", post_paths)

            # 9. Dispatch agent_followup creates linked task
            st, fu_res = self._req("POST", "/api/interactions/respond", {
                "request_id": "agent-task:task-99:blocked",
                "route": "agent_followup",
                "text": "绕开左侧纸箱再往前走 1 米",
                "context": {"task_id": "task-99"},
            })
            self.assertEqual(st, 200)
            task_posts = [b for m, p, b in self.upstream_calls if m == "POST" and p == "/agent/tasks"]
            self.assertEqual(len(task_posts), 1)
            self.assertIn("task-99", task_posts[0]["text"])
            self.assertIn("绕开左侧纸箱", task_posts[0]["text"])

        # 10. Observe-only mode blocks POST with 403
        with mock.patch.dict(os.environ, {"EDGE_CONSOLE_OBSERVE_ONLY": "1"}, clear=False):
            st, blocked_req = self._req("POST", "/api/interactions/request", {"request_id": "ro-1", "title": "x"})
            self.assertEqual(st, 403)
            self.assertEqual(blocked_req["code"], "console.observe_only")
            st, blocked_resp = self._req("POST", "/api/interactions/respond", {"request_id": "ro-1", "confirmed": True})
            self.assertEqual(st, 403)
            self.assertEqual(blocked_resp["code"], "console.observe_only")


if __name__ == "__main__":
    unittest.main()
