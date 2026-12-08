"""Persistent natural-language task supervisor. The ROS executive owns physical actions."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import re
import threading
import time
from urllib.request import urlopen
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from derived_tools import check_id, evaluate
import runtime_plugins
import skill_workflows
import soft_client
from planning import (OutcomeUnknown, Refused, Unavailable, binding, is_series, feedback_plan,
                      failure, http_json, plan, plan_read_only, registry, remote_failure, verification_plan)
from tracing import artifact, clean_text, diagnosis, exchange, sanitized
from kernel import authorization, feedback_admission, host, read_authority, task_facts, verification
from kernel.catalog import capability_view, plugin_view
from kernel.ledger import Journal, project_step, trigger_input, utc
from kernel.verification import finish_step
from kernel.worker import event_diagnosis, task_plan as run_task_plan, worker as run_worker
from edge_contracts.core_bridge import CoreBridgeClient, CoreBridgeError
from edge_contracts.errors import OperationCanceled
from edge_contracts.task_presentation import build_task_presentation


def _with_presentation(task, *, capabilities=None):
    if not isinstance(task, dict):
        return task
    view = dict(task)
    pres = build_task_presentation(view, capabilities=capabilities)
    if pres is not None:
        view["presentation"] = pres
    return view


def _process_rss_mib():
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def _rclpy_ok():
    import rclpy
    return rclpy.ok()


class BoundedThreadingHTTPServer(HTTPServer):
    """Bounded worker-pool HTTP server preventing unbounded thread growth on edge hardware (SDD-083)."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, *, max_workers=16, max_pending=64, request_timeout_s=10.0):
        self.max_workers = max(2, int(max_workers))
        self.max_pending = max(self.max_workers, int(max_pending))
        self.request_timeout_s = max(1.0, float(request_timeout_s))
        self._inflight_lock = threading.Lock()
        self._inflight = 0
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="agent-http")
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        with self._inflight_lock:
            if self._inflight >= self.max_pending:
                try:
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Type: application/json; charset=utf-8\r\n"
                        b"Content-Length: 43\r\nConnection: close\r\n\r\n"
                        b'{"code":"agent.overloaded","detail":"busy"}'
                    )
                except OSError:
                    pass
                self.shutdown_request(request)
                return
            self._inflight += 1
        self._pool.submit(self._process_request_thread, request, client_address)

    def _process_request_thread(self, request, client_address):
        try:
            try:
                request.settimeout(self.request_timeout_s)
            except OSError:
                pass
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            with self._inflight_lock:
                self._inflight = max(0, self._inflight - 1)

    def server_close(self):
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            self._pool.shutdown(wait=False)
        super().server_close()


class _BaseRobot:
    """Shared deterministic tool & mission dispatcher independent of ROS transport."""

    transport_name = "unknown"

    def odometry(self):
        raise NotImplementedError

    def geographic_position(self):
        port = os.environ.get("EDGE_CONSOLE_PORT", "8765")
        url = os.environ.get("EDGE_RTK_FRAME_URL", f"http://127.0.0.1:{port}/api/live-sensor-frame?sensor=rtk")
        try:
            with urlopen(url, timeout=1.5) as response:
                frame = json.loads(response.read(16385))
            fix = frame.get("rtk") or {}
            if frame.get("sensor") == "rtk":
                return {"frame": "WGS84", "source": frame.get("topic"), "latitude": fix.get("latitude"),
                        "longitude": fix.get("longitude"), "fresh": frame.get("fresh"),
                        "fix_quality": fix.get("fix_quality"), "age_s": frame.get("age_s")}
        except (OSError, ValueError, AttributeError):
            pass
        return {}

    def _get_mission_status(self, op):
        raise NotImplementedError

    def _submit_mission_waypoints(self, op, points):
        raise NotImplementedError

    def run(self, step, op, cap, trace=None, context=None):
        evidence = self._dispatch(step, op, cap, trace, context)
        if step["tool"] == "status" and step.get("status_frame") == "WGS84" and evidence is not None:
            fields = evidence if isinstance(evidence, dict) else {}
            lat, lon, age = fields.get("latitude"), fields.get("longitude"), fields.get("age_s")
            if not (fields.get("frame") == "WGS84" and isinstance(fields.get("source"), str) and fields["source"].strip()
                    and fields.get("fresh") is True and type(fields.get("fix_quality")) is int
                    and fields["fix_quality"] in (1, 2, 4, 5)
                    and all(type(n) in (float, int) and math.isfinite(n) for n in (lat, lon, age))
                    and abs(lat) <= 90 and abs(lon) <= 180 and 0 <= age <= 5):
                raise failure(Refused, "当前没有新鲜有效的 WGS84 经纬度观测，里程计 x/y 仅表示局部坐标",
                              "tool.gnss_unavailable", "gnss")
        return evidence

    def _dispatch(self, step, op, cap, trace, context):
        read_authority.authorize_dispatch([step])
        policy = os.getenv("EDGE_FEEDBACK_POLICY")
        if "feedback" in step and "physical_pin" in step:
            return feedback_admission.poll_or_issue(step, op, cap, policy, registry, owner_status=host.call_for,
                        issue=lambda: host.invoke(step, op, cap, trace, context, http_json))
        feedback_admission.authorize_dispatch(step, op, cap, policy, registry)
        if step["tool"] == "status" and not cap.get("endpoint") and "soft_pin" not in step and "derived" not in cap:
            if step.get("status_frame") == "WGS84":
                return self.geographic_position()
            return self.odometry()
        if "derived" in cap and not cap.get("endpoint") and "soft_pin" not in step:
            if is_series(cap):
                try:
                    evidence = evaluate(cap["derived"], step["args"])
                except ValueError as exc:
                    raise failure(Refused, str(exc), "tool.series_invalid", "arguments.series") from exc
                return {**evidence, "definition_version": cap["version"]}
            try:
                evidence = evaluate(cap["derived"], self.odometry())
            except ValueError as exc:
                raise failure(Unavailable, str(exc), "tool.derived_sample_invalid", "ros.odometry") from exc
            return {**evidence, "definition_version": cap["version"]}
        if step["tool"] == "inspect" and not cap.get("endpoint"):
            status = exchange(trace, "ros", "edge_core.get_mission", {"mission_id": op},
                              lambda: self._get_mission_status(op))
            binding_state = step.get("ros_binding")
            if not status["found"] and binding_state != "prepared":
                raise failure(OutcomeUnknown, "原操作可能已执行，ROS 内核查不到记录",
                              "navigation.mission_unaccounted", "edge_core")
            if binding_state != "bound":
                def submit():
                    res = self._submit_mission_waypoints(op, step["args"]["points"])
                    step["ros_binding"] = "bound" if res["accepted"] else "prepared"
                    return res
                step["ros_binding"] = "sent"
                response = exchange(trace, "ros", "edge_core.submit_mission",
                                    {"mission_id": op, "waypoints": step["args"]["points"]}, submit)
                if not response["accepted"]:
                    if "occupied" in response["detail"]:
                        raise failure(Unavailable, response["detail"], "core.base_occupied", "edge_core")
                    raise failure(Refused, response["detail"], "navigation.goal_rejected", "edge_core")
                if not status["found"] or response["state"] != status["state"]:
                    return None
            state = status["state"]
            if state in ("RUNNING", "CANCELING"):
                return None
            if state == "RECOVERY_REQUIRED":
                raise failure(OutcomeUnknown, status["detail"], "navigation.outcome_unknown", "edge_core")
            if state == "CANCELED":
                raise failure(OperationCanceled, status["detail"], "navigation.canceled", "edge_core")
            if state != "SUCCEEDED":
                raise failure(Refused, state + ": " + status["detail"], "navigation.failed", "edge_core")
            count = len(step["args"]["points"])
            if (status["verified_count"] != count or len(status["points"]) != count or
                    any(math.dist(point, target) > .12 for point, target in zip(status["points"], step["args"]["points"]))):
                raise failure(OutcomeUnknown, "巡检终态与有序点位的逐点验收不符", "tool.receipt_invalid", "edge_core")
            return {"mission_id": op, "verified_count": status["verified_count"], "points": status["points"]}
        return host.invoke(step, op, cap, trace, context, http_json)


class HttpCoreRobot(_BaseRobot):
    """Zero-rclpy Robot adapter backed by C++20 `edge_core` CoreHttpBridge (SDD-083)."""

    transport_name = "http_bridge"

    def __init__(self, bridge_url, *, timeout_s=4.0):
        self.bridge = CoreBridgeClient(bridge_url, timeout_s=timeout_s)

    def odometry(self):
        try:
            return self.bridge.odometry()
        except CoreBridgeError as exc:
            raise failure(Unavailable, str(exc), exc.code, "ros.odometry") from exc

    def _get_mission_status(self, op):
        try:
            return self.bridge.get_mission(op)
        except CoreBridgeError as exc:
            if exc.code == "tool.receipt_invalid":
                raise failure(OutcomeUnknown, "巡检回执含非有限坐标", "tool.receipt_invalid", "edge_core") from exc
            raise failure(Unavailable, str(exc), exc.code, "edge_core") from exc

    def _submit_mission_waypoints(self, op, points):
        try:
            return self.bridge.submit_mission(op, points, continuous=False)
        except CoreBridgeError as exc:
            raise failure(Unavailable, str(exc), exc.code, "edge_core") from exc


class Robot(_BaseRobot):
    """Legacy rclpy Robot adapter (lazily imports rclpy only when instantiated)."""

    transport_name = "rclpy"

    def __init__(self, odom_topic=None):
        import rclpy  # noqa: F401
        from rclpy.node import Node
        from rclpy.qos import qos_profile_sensor_data
        from nav_msgs.msg import Odometry
        from edge_interfaces.srv import GetMission, SubmitMission

        self._node = Node("edge_language_agent")
        self._SubmitMission = SubmitMission
        self._GetMission = GetMission
        if not os.getenv("EDGE_FEEDBACK_POLICY") and "EDGE_AUTONOMOUS_READ_POLICY" not in os.environ:
            self.submit = self._node.create_client(SubmitMission, "/edge/submit_mission")
            self.query = self._node.create_client(GetMission, "/edge/get_mission")
        self.sample = None
        self._odom_topic = odom_topic or os.getenv("EDGE_AGENT_ODOM_TOPIC", "/odom")
        self._node.create_subscription(Odometry, self._odom_topic, self.receive_odom, qos_profile_sensor_data)

    @property
    def ros_node(self):
        return self._node

    def destroy_node(self):
        return self._node.destroy_node()

    def receive_odom(self, msg):
        stamp = msg.header.stamp
        position = msg.pose.pose.position
        q = msg.pose.pose.orientation
        if not all(math.isfinite(v) for v in (position.x, position.y, q.w, q.x, q.y, q.z, msg.twist.twist.linear.x)):
            self.sample = None
            return
        if self.sample and stamp == self.sample[1].header.stamp:
            return
        self.sample = time.monotonic(), msg

    def call(self, client, req):
        if not client.wait_for_service(timeout_sec=1):
            raise Unavailable(f"{client.srv_name} 尚未就绪")
        future = client.call_async(req)
        done = threading.Event()
        future.add_done_callback(lambda _: done.set())
        if not done.wait(4):
            client.remove_pending_request(future)
            raise Unavailable(f"{client.srv_name} 回执超时")
        return future.result()

    def odometry(self):
        sample = self.sample
        if not sample or time.monotonic() - sample[0] > 2:
            raise failure(Unavailable, "等待新鲜里程计", "tool.odom_stale", "ros.odometry")
        msg = sample[1]
        p = msg.pose.pose.position
        q = msg.pose.pose.orientation
        out = {"source": self._node.resolve_topic_name(self._odom_topic), "frame": msg.header.frame_id,
               "stamp_ns": msg.header.stamp.sec * 1000000000 + msg.header.stamp.nanosec,
               "stamp": {"sec": msg.header.stamp.sec, "nanosec": msg.header.stamp.nanosec}, "x": p.x, "y": p.y,
               "yaw": math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z)),
               "speed": msg.twist.twist.linear.x}
        if math.isfinite(msg.twist.twist.angular.z):
            out["yaw_rate"] = msg.twist.twist.angular.z
        return out

    def _get_mission_status(self, op):
        s = self.call(self.query, self._GetMission.Request(mission_id=op))
        points = [[p.x, p.y] for p in s.evidence]
        if any(not math.isfinite(v) for xy in points for v in xy):
            raise failure(OutcomeUnknown, "巡检回执含非有限坐标", "tool.receipt_invalid", "edge_core")
        return {"found": s.found, "state": s.state, "detail": s.detail, "verified_count": s.verified_count, "points": points}

    def _submit_mission_waypoints(self, op, points):
        from geometry_msgs.msg import Point
        pts = [Point(x=float(x), y=float(y)) for x, y in points]
        s = self.call(self.submit, self._SubmitMission.Request(mission_id=op, waypoints=pts))
        return {"accepted": s.accepted, "state": s.state, "detail": s.detail}


def task_plan(journal, task, trace):
    feedback = os.getenv("EDGE_FEEDBACK_POLICY")
    intent = journal.soft_intent(task["id"])
    history = task["steps"]
    feedback_bound = isinstance(intent, dict) or any("feedback" in step for step in history)
    if feedback_bound:
        if not feedback:
            if intent is not None:
                raise feedback_admission.hold("原反馈工位已撤下，待核对本轮物理预约")
            raise Refused("原反馈规划策略已撤销")
    elif feedback and history and intent is None:
        if task["cursor"] >= len(history):
            raise Refused("普通计划已无待执行步骤，请核对原任务回执")
        return task["provider"], history
    elif not feedback or intent is not None or journal.operator_intent(task["id"]):
        return run_task_plan(journal, task, trace, registry=registry, planner=plan,
                             read_only_planner=plan_read_only, freeze=host.freeze)
    if read_authority.load() is not None or (task.get("trigger") or {}).get("read_only_tool"):
        raise Refused("反馈规划工位与只读续办策略不兼容")
    matches = [] if feedback_bound else skill_workflows.station_direct_matches(task["text"])
    grants = authorization.direct_tool_grants(feedback) if matches else None
    if grants is not None:
        if len(matches) != 1:
            raise failure(Refused, "多项直达 Skill 同时匹配，请明确任务", "planner.ambiguous_direct_skill", "planner")
        skill, proposal = matches[0]
        caps = registry()
        for name in skill["atomic_tools"]:
            authorization.require_direct_tool(name, caps.get(name), grants)
        provider, steps = plan(task["text"], caps, trace, direct_match=proposal)
        for step in steps:
            step["station_direct"] = {name: grants[name] for name in skill["atomic_tools"]}
        return provider, steps
    return feedback_admission.plan_round(journal, task, trace, feedback, registry=registry,
                                         planner=feedback_plan, physical_request=host.plugin_tracks.physical_request)


def worker(journal, robot, planning, verifying=False, keep_running=None):
    return run_worker(journal, robot, planning, verifying, keep_running=keep_running or _rclpy_ok,
                      plan_task=task_plan, registry=registry, services=runtime_plugins)


def prepare_verification(step, cap):
    return verification.prepare_verification(step, cap, runtime_plugins)


def verify_candidate(journal, task, step, op, trace):
    return verification.verify_candidate(journal, task, step, op, trace, runtime_plugins)


class Handler(BaseHTTPRequestHandler):
    def task_view(self, task):
        expires, caps = getattr(self.server, "presentation_catalog", (0, None))
        return _with_presentation(task, capabilities=caps if time.monotonic() < expires else None)

    def log_message(self,*_):
        pass

    def send(self,status,value):
        data=json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path=urlsplit(self.path)
        if path.path=="/agent/health":
            return self.send(200, {
                "status": "ok",
                "engine": getattr(self.server, "engine_mode", "python_rclpy"),
                "transport": getattr(self.server, "transport_name", "rclpy"),
                "core_bridge_url": getattr(self.server, "core_bridge_url", None),
                "max_http_workers": getattr(self.server, "max_workers", None),
                "rss_mib": _process_rss_mib(),
            })
        if path.path in task_facts.ROUTES:
            return self.send(*task_facts.read_request(path.path, path.query, self.server.task_db, self.server.registry_db))
        if path.path=="/agent/capabilities":
            query = parse_qs(path.query, keep_blank_values=True)
            options = {}
            if "goal_tool" in query or "text" in query:
                if (set(query) != {"goal_tool","text"} or any(len(row)!=1 for row in query.values())
                    or not runtime_plugins.NAME.fullmatch(query["goal_tool"][0]) or not 1 <= len(query["text"][0]) <= 512):
                    return self.send(400, {"code":"catalog.invalid_goal_draft"})
                options = {k:v[0] for k,v in query.items()}
            try:
                capabilities = capability_view(runtime_plugins.snapshot, **options)
            except Unavailable as exc:
                self.server.presentation_catalog = (0, None)
                return self.send(503, {"code":exc.code,"origin":exc.origin,"detail":str(exc)})
            self.server.presentation_catalog = (time.monotonic() + 15, capabilities.get("capabilities"))
            return self.send(200,capabilities)
        if path.path=="/agent/skills":
            try:
                caps = registry()
            except runtime_plugins.PluginUnavailable as exc:
                return self.send(503, {"code":exc.code,"detail":str(exc)})
            return self.send(200, skill_workflows.catalog_view(caps))
        if path.path=="/agent/plugins":
            try:
                directory = self.server.registry_observer.observe()
            except runtime_plugins.PluginUnavailable as exc:
                return self.send(503, {"code":exc.code,"detail":str(exc)})
            if parse_qs(path.query).get("schema") == ["2"]:
                try:
                    return self.send(200, plugin_view(directory))
                except soft_client.SoftError as exc:
                    return self.send(503, {"code":exc.code, "detail":str(exc)})
            return self.send(200,directory)
        if path.path=="/agent/services":
            query = parse_qs(path.query, keep_blank_values=True)
            name = query.get("name", [""])[0]
            expected = query.get("binding", [None])[0]
            if (set(query) - {"name","binding"} or any(len(v) != 1 for v in query.values())
                    or not runtime_plugins.NAME.fullmatch(name)
                    or expected is not None and not re.fullmatch(r"[0-9a-f]{64}", expected)):
                return self.send(400, {"code":"plugin.lookup_invalid","detail":"expected a service name and optional SHA-256 binding"})
            try:
                resolved = host.resolve_service(name, expected)
            except runtime_plugins.PluginUnavailable as exc:
                return self.send(409, {"code":exc.code,"detail":str(exc)})
            return self.send(200, resolved)
        if path.path=="/agent/tasks":
            key=parse_qs(path.query).get("id",[""])[0]
            task=self.server.journal.get(key)
            if task:
                query=parse_qs(path.query)
                try:
                    after=int(query["after"][0]) if "after" in query else None
                    limit=int(query.get("limit",["128"])[0])
                    task["events"],task["events_has_more"]=self.server.journal.event_page(key,after,limit)
                except ValueError:
                    return self.send(400,{"detail":"事件分页参数无效"})
                return self.send(200,self.task_view(task))
        self.send(404,{"detail":"未找到记录"})

    def do_POST(self):
        if self.path not in ("/agent/tasks","/agent/retry","/agent/pause","/agent/resume"):
            return self.send(404,{})
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=80000:
                raise ValueError("请求长度无效")
            request=json.loads(self.rfile.read(size))
            if not isinstance(request,dict):
                raise ValueError("请求必须是对象")
            key=request.get("id")
            text=request.get("text")
            if (key is not None or self.path in ("/agent/retry","/agent/pause","/agent/resume")) and (
                    not isinstance(key,str) or not re.fullmatch(r"[\w.-]{1,96}",key)):
                raise ValueError("ID 格式无效")
            if self.path=="/agent/retry":
                return self.send(202,self.task_view(self.server.journal.retry(key)))
            if self.path=="/agent/pause":
                reason = request.get("reason")
                if reason is not None and (not isinstance(reason, str) or len(reason) > 512):
                    raise ValueError("暂停原因应为不超过 512 字符的文本")
                return self.send(202,self.task_view(self.server.journal.pause(key, reason=reason)))
            if self.path=="/agent/resume":
                return self.send(202,self.task_view(self.server.journal.resume(key)))
            if not isinstance(text,str) or not 1<=len(text.strip())<=4096:
                raise ValueError("任务文本长度应为 1–4096 字符")
            kwargs = {"entity_binding": request["entity_binding"]} if "entity_binding" in request else {}
            if "entity_binding" in kwargs and kwargs["entity_binding"] is None:
                raise ValueError("entity_binding_mismatch")
            self.send(202,self.task_view(self.server.journal.create(key,text.strip(),request.get("trigger"),**kwargs)))
        except (TypeError,ValueError) as exc:
            self.send(400,{"detail":str(exc)})
        except Refused as exc:
            self.send(409,{"detail":str(exc)})
        except KeyError:
            self.send(404,{"detail":"未找到记录"})


def _spin_robot(robot):
    import rclpy
    from rclpy.executors import ExternalShutdownException
    try:
        rclpy.spin(getattr(robot, "ros_node", robot))
    except (ExternalShutdownException, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    task_dir = Path(os.getenv("EDGE_TASK_DIR", "/var/lib/edge-tasks"))
    journal = Journal(task_dir)
    stop = threading.Event()
    bridge_url = os.getenv("EDGE_CORE_BRIDGE_URL", "").strip()
    use_http_bridge = bool(bridge_url)
    if use_http_bridge:
        robot = HttpCoreRobot(bridge_url)
        keep_running = lambda: not stop.is_set()
    else:
        import rclpy
        rclpy.init()
        robot = Robot()
        threading.Thread(target=_spin_robot, args=(robot,), daemon=True).start()
        keep_running = rclpy.ok

    for planning in (True, False):
        threading.Thread(target=worker, args=(journal, robot, planning, False, keep_running), daemon=True).start()
    threading.Thread(target=worker, args=(journal, robot, False, True, keep_running), daemon=True).start()

    max_workers = int(os.getenv("EDGE_AGENT_MAX_HTTP_WORKERS", "16"))
    bind_host = os.getenv("EDGE_AGENT_BIND", "0.0.0.0")
    bind_port = int(os.getenv("EDGE_AGENT_PORT", "8090"))
    server = BoundedThreadingHTTPServer((bind_host, bind_port), Handler, max_workers=max_workers)
    server.engine_mode = "python_zero_rclpy" if use_http_bridge else "python_rclpy"
    server.transport_name = robot.transport_name
    server.core_bridge_url = bridge_url or None
    server.task_db = task_dir / "tasks.db"
    server.registry_db = task_dir / "module-events.sqlite"
    server.journal = journal
    server.registry_observer = runtime_plugins.RegistryObserver(server.registry_db)
    monitor = threading.Thread(target=server.registry_observer.run, args=(stop,), daemon=True)
    monitor.start()
    if host.enabled():
        threading.Thread(target=journal.settle_soft, args=(stop,), daemon=True).start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        monitor.join(timeout=2)
        if not use_http_bridge:
            import rclpy
            rclpy.try_shutdown()
