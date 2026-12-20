"""Deployment-owned DSH motion endpoint for the isolated fixed-target campus fixture."""
import argparse
import asyncio
import hashlib
import json
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import threading
from contextlib import contextmanager
import time
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from physical_controller import Controller, deployment_owner, serve
from physical_ledger import InvalidPhysicalArguments, PhysicalLedger, digest, require
from edge_contracts.descriptor import binding
from navigation.planar_pose import wrap_yaw


PROFILE = Path("/opt/edge/calibration/station/tools/plan_capture_views.json")
SENSORS = Path("/opt/edge/calibration/station/gazebo-fixed-rover.json")
CONTROL_FILE = Path(__file__).resolve().parents[1]/"scripts/lingao_control/lingao-chassis-control.json"
CONTROL = json.loads(CONTROL_FILE.read_bytes())
TOOL = "move_to_pose"
GUARDS = {"ROS_DOMAIN_ID":"197", "GZ_PARTITION":"edge_fixed_rover_197", "EDGE_MOTION_SITE":"fixed_calibration/lingao"}
HARDWARE_SITE = "hardware_calibration/lingao"
FIELDS = ("x_m","y_m","yaw_rad")


def sensors_path():
    custom = os.getenv("EDGE_CALIBRATION_PROFILE")
    if os.getenv("EDGE_MOTION_SITE") == HARDWARE_SITE and custom:
        return Path(custom)
    return SENSORS


def is_hardware_site():
    return os.getenv("EDGE_MOTION_SITE") == HARDWARE_SITE


def guard_site():
    site = os.getenv("EDGE_MOTION_SITE")
    if site == HARDWARE_SITE:
        if (os.getenv("EDGE_CAL_ATTENDED_MOTION") != "1"
                or os.getenv("EDGE_CALIBRATION_READONLY_HARDWARE") == "1"
                or os.getenv("GZ_PARTITION", "") != ""
                or not re.fullmatch(r"[0-9]{1,3}", os.getenv("ROS_DOMAIN_ID", ""))):
            raise RuntimeError("hardware attended motion context mismatch")
        prof_file = sensors_path()
        if not prof_file.is_file() or json.loads(prof_file.read_bytes()).get("environment") != "hardware":
            raise RuntimeError("hardware calibration profile required")
        return
    if any(os.getenv(key) != value for key,value in GUARDS.items()):
        raise RuntimeError("deployment context mismatch")


def deploy_profile():
    files = [Path(__file__), Path(__file__).with_name("view_motion_actors.py"),
             Path(__file__).with_name("target_tracking.py"),
             Path(__file__).with_name("wheel_gyro_odometry.py"),
             Path("/opt/edge/agent/physical_ledger.py"), Path("/opt/edge/agent/physical_controller.py")]
    if is_hardware_site() and os.getenv("EDGE_HW_MOTION_OWNER") == "survey":
        from ros_adapter import guarded_survey
        files.append(Path(guarded_survey.__file__))
    revision = digest({f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in files})
    chassis_sha = hashlib.sha256(CONTROL_FILE.read_bytes()).hexdigest()
    site_guards = (
        {"ROS_DOMAIN_ID": os.getenv("ROS_DOMAIN_ID", ""), "EDGE_MOTION_SITE": HARDWARE_SITE, "attended": "1"}
        if is_hardware_site() else GUARDS
    )
    sensor_file = sensors_path()
    pin = {"class":"physical","plugin_id":"navigation.pose_motion","name":TOOL,"version":"1.5.14",
           "resource_id":"rover.base","provider_id":"navigation.pose_executor","verifier_id":"navigation.pose_witness",
           "content_digest":revision,"binding":digest([revision,site_guards,chassis_sha,hashlib.sha256(sensor_file.read_bytes()).hexdigest()])}
    return {"pin":pin,"lease_ms":420000,"health_ttl_ms":6500,"min_quiet_ns":int(CONTROL["stationary_seconds"]*1e9),
            "chassis_profile_sha256":chassis_sha}


def resolve_goal(task, index, ref, owner, expected_binding, planner_sha, tracking_target=None, reverse_allowed=False,
                 *, require_spatial=False):
    require(owner.get("id") == task and owner.get("state") == "PLANNING" and len(owner.get("steps", [])) == index-1,
            "navigation.goal_unbound","expected current task and pending plan index")
    for i in range(index-2, -1, -1):
        step = owner["steps"][i]
        require(step.get("status") == "SUCCEEDED" and not step.get("physical_pin"),
                "navigation.goal_stale","a physical operation intervened after view planning")
        if step["tool"] != "plan_capture_views":
            continue
        e = step.get("evidence") or {}
        source = e.get("source", {})
        op = f"{task}/step/{i+1}"
        require(step.get("binding") == expected_binding and step.get("operation_id") == op
                and source.get("task_id") == task and source.get("operation_id") == op
                and e.get("outcome") == "candidate_views" and e.get("base_goal_available") is True
                and e.get("goal_frame") == "base_link" and source.get("planner_sha256") == planner_sha
                and re.fullmatch(r"[0-9a-f]{64}", str(source.get("archive_sha256")))
                and re.fullmatch(r"[1-9][0-9]{0,18}", str(source.get("stamp_ns"))),
                "navigation.goal_unbound","view observation lacks its original source and mount")
        matches = [row for row in e.get("candidates",[]) if row.get("candidate_ref") == ref]
        require(len(matches) == 1,"navigation.goal_unbound","view reference is absent from the latest plan")
        goal = matches[0].get("base_goal",{})
        require(goal.get("reference_frame") == "base_link" and goal.get("mount_reference")
                and all(type(goal.get(k)) in (float,int) and math.isfinite(goal[k]) for k in FIELDS)
                and .025 <= math.hypot(goal["x_m"],goal["y_m"]) <= 3.0 and abs(goal["yaw_rad"]) <= math.pi,
                "navigation.goal_outside_envelope","candidate exceeds this deployment envelope")
        resolved = {"goal_ref":ref,"translation_heading":[goal[k] for k in FIELDS],
                    "stamp_ns":int(source["stamp_ns"]),"source_operation":op,"archive_sha256":source["archive_sha256"]}
        if tracking_target:
            track = goal.get("tracking") or {}
            margin = track.get("min_margin_px")
            require(track.get("target") == tracking_target and type(margin) in (int,float)
                    and math.isfinite(margin) and margin > 0 and (goal["x_m"] > 0 or reverse_allowed and goal["x_m"] < 0),
                    "navigation.goal_unbound","current view lacks an authorized target-tracking plan")
            resolved["tracking_target"] = tracking_target
            resolved["reverse"] = goal["x_m"] < 0
        if require_spatial:
            epoch = source.get("origin_epoch")
            clear = matches[0].get("predicted_camera",{}).get("clearance_margin_m")
            require(e.get("reachability_checked") is True and re.fullmatch(r"[a-f0-9]{32}:[1-9][0-9]*", str(epoch))
                    and type(clear) in (int,float) and math.isfinite(clear) and clear > 0,
                    "navigation.goal_unbound","view has no source-bound clearance and boot origin")
            resolved["origin_epoch"] = epoch
        return resolved
    raise InvalidPhysicalArguments("navigation.goal_unbound","no view planning receipt for this task")


def resolve_live(task, index, ref):
    client = build_opener(ProxyHandler({}))
    agent_base = os.getenv("EDGE_AGENT_URL", "http://agent:8090").rstrip("/")
    with client.open(f"{agent_base}/agent/tasks?"+urlencode({"id":task,"limit":1}),timeout=3) as response:
        owner = json.loads(response.read(2_000_000))
    planner = Path("/opt/edge/calibration/view_planner.py")
    profile = json.loads(sensors_path().read_bytes())
    tracking = profile.get("view_tracking",{})
    return resolve_goal(task,index,ref,owner,binding(json.loads(PROFILE.read_bytes())),
                        hashlib.sha256(planner.read_bytes()).hexdigest(),
                        tracking.get("target"), reverse_limit(tracking) > 0,
                        require_spatial=bool(profile.get("capture_navigation")))


def motion_limits(tracking):
    base = CONTROL["command_limits"]
    tracking = tracking or {}
    fwd = tracking.get("forward_limit_mps", base["forward_mps"])
    yaw = tracking.get("yaw_limit_radps", base["yaw_radps"])
    if type(fwd) not in (int, float) or not 0 < fwd <= 0.30:
        raise ValueError("invalid_forward_limit")
    if type(yaw) not in (int, float) or not 0 < yaw <= 0.40:
        raise ValueError("invalid_yaw_limit")
    return {"forward_mps": float(fwd), "yaw_radps": float(yaw)}


def reverse_limit(tracking):
    limit = (tracking or {}).get("reverse_limit_mps", 0)
    fwd = motion_limits(tracking)["forward_mps"]
    if type(limit) not in (int, float) or not 0 <= limit <= fwd:
        raise ValueError("invalid_reverse_limit")
    return float(limit)


OPERATOR_LOCK_FILE = Path("/guard-state/operator_board_lock")


def write_guard_record(path, record):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record), encoding="utf-8")
    tmp.replace(path)


def rearm_request_active(request):
    age = time.monotonic_ns() - request["requested_ns"]
    return 0 <= age < 1_000_000_000


def stop_marker_generation(latch):
    try:
        stat = latch.stat()
        return [stat.st_ino, stat.st_mtime_ns]
    except FileNotFoundError:
        return None


class ViewLedger(PhysicalLedger):
    claim_kind = "execute"
    # ViewController.scope() requires the binding each actor computes from its own source files.
    actors_bind_code = True

    def __init__(self, *args, **kwargs):
        self._lock_mutex = threading.RLock()
        super().__init__(*args,**kwargs)
        self.db.execute("CREATE TABLE IF NOT EXISTS view_goals(op TEXT PRIMARY KEY,goal TEXT NOT NULL)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS operator_locks("
            "resource TEXT PRIMARY KEY, locked INTEGER NOT NULL, task_id TEXT, op TEXT, reason TEXT, updated_ns INTEGER NOT NULL)"
        )

    @contextmanager
    def write(self):
        # The lock HTTP server and physical sockets share a single SQLite connection.
        with self._lock_mutex, super().write():
            yield

    def operator_lock_info(self):
        with self._lock_mutex:
            row = self.db.execute(
                "SELECT locked, task_id, op, reason, updated_ns FROM operator_locks WHERE resource='rover.base'"
            ).fetchone()
            locked, task, op, reason, stamp = row or (False, None, None, None, 0)
            try:
                marker = json.loads(OPERATOR_LOCK_FILE.read_bytes())
                if not isinstance(marker, dict) or not marker.get("task_id") or not marker.get("op"):
                    raise ValueError("invalid operator lock marker")
                if (task, op) != (marker["task_id"], marker["op"]):
                    # Crash between the guard-file write and SQLite commit. Preserve the
                    # physical inhibit until the two owners are reconciled on site.
                    locked, task, op, reason = True, None, None, "operator_lock_reconciliation_required"
                else:
                    locked = True
            except FileNotFoundError:
                pass
            except (ValueError, OSError):
                locked, task, op, reason = True, None, None, "operator_lock_reconciliation_required"
            unsettled = self.db.execute("SELECT COUNT(*) FROM physical_ops WHERE resource='rover.base' AND settled=0").fetchone()[0]
            return {"locked": bool(locked), "task_id": task, "operation_id": op,
                    "reason": reason, "updated_ns": int(stamp or 0), "unsettled_operations": unsettled}

    def is_operator_locked(self, task_id=None):
        return self.operator_lock_info()["locked"]

    def set_operator_lock(self, task_id, operation_id, reason):
        with self.write():
            require(bool(task_id) and bool(operation_id) and reason != "zone_clear",
                    "navigation.operator_lock_invalid", "operator assistance must identify its task and operation")
            info = self.operator_lock_info()
            require(not is_hardware_site() or OPERATOR_LOCK_FILE.parent.is_dir(),
                    "navigation.operator_lock_unavailable", "operator guard storage is unavailable")
            if info["locked"]:
                require(info["task_id"] == task_id, "navigation.operator_in_zone",
                        "another task owns the operator lock on this chassis")
                if (info["operation_id"] == operation_id and info["reason"] != "zone_clear"
                        and OPERATOR_LOCK_FILE.exists()):
                    return {"locked": True, "task_id": task_id}
            active = self.db.execute("SELECT op FROM physical_ops WHERE settled=0 AND state IN ('RESERVED','OFFERED','CLAIMED','CANDIDATE','RECOVERY_REQUIRED')").fetchone()
            require(active is None, "navigation.motion_in_progress", "cannot engage operator board lock while motion is active")
            # The human confirmation carries the station's wall-clock stamp on the same host.
            now_ns = time.time_ns()
            self.db.execute(
                "INSERT INTO operator_locks(resource,locked,task_id,op,reason,updated_ns) VALUES('rover.base',1,?,?,?,?) "
                "ON CONFLICT(resource) DO UPDATE SET locked=1,task_id=excluded.task_id,op=excluded.op,"
                "reason=excluded.reason,updated_ns=excluded.updated_ns",
                (task_id, operation_id, reason, now_ns),
            )
            if OPERATOR_LOCK_FILE.parent.is_dir():
                OPERATOR_LOCK_FILE.write_text(json.dumps({"task_id": task_id, "op": operation_id, "ns": now_ns}), encoding="utf-8")
            self.event("rover.base", "operator.locked", None, target_task_id=task_id, source_operation_id=operation_id)
        return {"locked": True, "task_id": task_id}

    def clear_operator_lock(self, task_id, confirmed_at_ns):
        with self._lock_mutex:
            with self.write():
                info = self.operator_lock_info()
                require(info["task_id"] == task_id and bool(task_id), "navigation.operator_lock_owner_mismatch",
                        "only the task that requested operator assistance may confirm zone clearance")
                if info["locked"] and info["reason"] != "zone_clear":
                    require(info["updated_ns"] <= int(confirmed_at_ns) <= time.time_ns(),
                            "navigation.operator_confirmation_stale", "confirmation does not cover the current operator lock")
                    self.db.execute("UPDATE operator_locks SET locked=0,reason='zone_clear',updated_ns=? WHERE resource='rover.base'",
                                    (int(confirmed_at_ns),))
                    self.event("rover.base", "operator.zone_clear", None, target_task_id=task_id, confirmed_at_ns=int(confirmed_at_ns))
                else:
                    confirmed_at_ns = info["updated_ns"]
            # Leave the guard inhibited until the clearance transaction has committed.
            OPERATOR_LOCK_FILE.unlink(missing_ok=True)
            return {"locked": False, "task_id": task_id, "confirmed_at_ns": int(confirmed_at_ns)}

    def rearm_hardware_guard(self, task_id, confirmed_at_ns, operation_id):
        require(is_hardware_site(), "navigation.site_mismatch", "hardware guard rearm applies only to this hardware site")
        require(isinstance(operation_id, str) and re.fullmatch(r"[A-Za-z0-9][\w.-]{0,95}", operation_id, re.ASCII),
                "navigation.rearm_invalid", "a new, bounded recovery operation ID is required")
        folder = OPERATOR_LOCK_FILE.parent
        with self._lock_mutex:
            info = self.operator_lock_info()
            require(not info["locked"] and info["reason"] == "zone_clear" and task_id == info["task_id"]
                    and type(confirmed_at_ns) is int and confirmed_at_ns == info["updated_ns"],
                    "navigation.operator_confirmation_stale", "rearm requires the original task and its confirmed zone-clear receipt")
            unsettled = self.db.execute("SELECT 1 FROM physical_ops WHERE resource='rover.base' AND settled=0 LIMIT 1").fetchone()
            require(not unsettled, "navigation.motion_in_progress", "physical operation awaits settlement")
            key = hashlib.sha256(json.dumps([task_id, confirmed_at_ns, operation_id]).encode()).hexdigest()
            consumed = folder / ("rearmed-" + key)
            latch = folder / "software_stop"
            if consumed.exists():
                return {"rearmed": True, "replayed": True, "operation_id": operation_id, "currently_latched": latch.exists()}
            require(folder.is_dir(), "navigation.guard_unavailable", "guard control volume unavailable")
            request = {"key": key, "task_id": task_id, "requested_ns": time.monotonic_ns(),
                       "stop_generation": stop_marker_generation(latch)}
            pending, response = folder / "rearm-request.json", folder / "rearm-response.json"
            # Serialization also prevents an operator lock or motion reservation racing clearance.
            write_guard_record(pending, request)
            try:
                while rearm_request_active(request):
                    if response.is_file():
                        result = json.loads(response.read_bytes())
                        if (result.get("key"), result.get("requested_ns")) == (key, request["requested_ns"]):
                            result = {**result, "operation_id": operation_id, "currently_latched": latch.exists()}
                            with self.write():
                                self.event("rover.base", "operator.guard_rearm", None, target_task_id=task_id,
                                           source_operation_id=operation_id, rearmed=result["rearmed"], reason=result["reason"])
                            return result
                    time.sleep(.025)
            finally:
                pending.unlink(missing_ok=True)
            return {"rearmed": consumed.exists(), "operation_id": operation_id, "currently_latched": latch.exists(),
                    "reason": "guard_response_unavailable"}

    def check_arguments(self, device, arguments):
        if (not isinstance(arguments,dict) or set(arguments) != {"goal_ref"}
                or not re.fullmatch(r"view\.[0-9a-f]{20}", str(arguments["goal_ref"]))):
            raise InvalidPhysicalArguments("navigation.goal_unbound","select one original view reference")

    def _reserve_step(self, task, index, step):
        require(not is_hardware_site() or os.getenv("EDGE_HW_MOTION_OWNER", "calibration") == "calibration",
                "navigation.chassis_owner_mismatch", "survey owns this chassis")
        require(not self.is_operator_locked(),
                "navigation.operator_in_zone",
                "operator has not confirmed exiting the vehicle motion zone")
        if is_hardware_site():
            folder = OPERATOR_LOCK_FILE.parent
            require(not (folder / "software_stop").exists(), "navigation.hardware_guard_latched", "hardware guard is latched")
            pending = folder / "rearm-request.json"
            if pending.exists():
                require(not rearm_request_active(json.loads(pending.read_bytes())), "navigation.rearm_pending", "guard rearm in progress")
        op = super()._reserve_step(task,index,step)
        goal = resolve_live(task,index,step["args"]["goal_ref"])
        self.db.execute("INSERT INTO view_goals VALUES(?,?)",(op,json.dumps(goal)))
        return op

    def goal(self, op):
        return json.loads(self.db.execute("SELECT goal FROM view_goals WHERE op=?", (op,)).fetchone()[0])

    def candidate(self, lease, measurement):
        op = lease["operation_id"]
        with self.write():
            self.assert_active(lease)
            expected = self.goal(op)
            require(measurement == {"goal_ref":expected["goal_ref"],"outcome":"arrived"},
                    "tool.receipt_invalid","expected original goal")
            evidence = dict(measurement, observe_after_ns=self.clock(), source_operation=expected["source_operation"])
            self.db.execute("UPDATE physical_ops SET state='CANDIDATE',candidate=? WHERE op=?", (json.dumps(evidence),op))
            self.event(lease["resource_id"],"execute.candidate",op)
        return self.status(op)

    def verify(self, proof, *, source):
        op = proof["operation_id"]
        expected_frame = CONTROL["odometry"]["parent_frame"] if is_hardware_site() else "world"
        with self.write():
            row = self.status(op)
            pin, lease = row["pin"],row["lease"]
            device = self._match(pin)
            if row["state"] in ("SUCCEEDED","FAILED"):
                derived = {"target_pose","position_error_m","heading_error_rad","measured_translation_m","chassis_profile_sha256"}
                original = {k:v for k,v in row["proof"].items() if k not in derived}
                require(proof == original, "plugin.verifier_invalid", "changed independent witness")
                return row
            require(row["state"] == "CANDIDATE" and source == pin["verifier_id"]
                    and device["camera_instance"] != device["verifier_instance"]
                    and device["camera_instance"] and device["verifier_instance"]
                    and proof["epoch"] == device["epoch"] == lease["epoch"] and proof["boot_id"] == lease["boot_id"]
                    and proof["goal_ref"] == self.goal(op)["goal_ref"] and proof["sample_count"] >= 3
                    and row["candidate"]["observe_after_ns"] < proof["first_ns"] < proof["last_ns"] <= self.clock()
                    and proof["last_ns"]-proof["first_ns"] >= device["deployment"]["min_quiet_ns"]
                    and self.clock()-proof["last_ns"] < 1000000000
                    and proof["frame_id"]==expected_frame and proof["axes"]==CONTROL["axes"],
                    "plugin.verifier_invalid","missing original operation and fresh stationary witness")
            start, end = proof["start_pose"], proof["stop_pose"]
            require(all(isinstance(p,list) and len(p)==3 and all(type(x) in (int,float) and math.isfinite(x) for x in p)
                        for p in (start,end)), "plugin.verifier_invalid","invalid pose witness")
            expected = absolute_goal(start, self.goal(op)["translation_heading"])
            passed = (math.dist(expected[:2],end[:2]) <= .10 and abs(wrap_yaw(expected[2]-end[2])) < .055
                      and math.dist(start[:2],end[:2]) >= .025 and 0 <= proof["max_linear_mps"] < .025
                      and 0 <= proof["max_angular_radps"] < .05)
            verified = {**proof,"target_pose":list(expected),"position_error_m":math.dist(expected[:2],end[:2]),
                        "heading_error_rad":abs(wrap_yaw(expected[2]-end[2])),
                        "measured_translation_m":math.dist(start[:2],end[:2]),
                        "chassis_profile_sha256":device["deployment"]["chassis_profile_sha256"]}
            self.db.execute("UPDATE physical_ops SET state=?,proof=? WHERE op=?",
                            ("SUCCEEDED" if passed else "FAILED",json.dumps(verified),op))
            self.event(pin["resource_id"],"execute.verified",op,arrived=passed)
        return self.status(op)


def absolute_goal(start, local):
    x,y,yaw = start
    dx,dy,turn = local
    return x+math.cos(yaw)*dx-math.sin(yaw)*dy, y+math.sin(yaw)*dx+math.cos(yaw)*dy, wrap_yaw(yaw+turn)


class ViewController(Controller):
    socket_roles = ("agent","executor","verifier")
    verification_error = "navigation.pose_verification_failed"

    def scope(self):
        return {"binding":self.pin["binding"]}

    def capability(self):
        return {"effect":"actuation","parameters":{"goal_ref":"string"},
                "description":"Drive the rover to one stamped, approved pose and final heading. Select goal_ref from the latest capture view options of this task. Stop and independently verify arrival."}

    def command(self, role, data):
        require(data["action"] != "freeze_plan","plugin.permission_denied","one feedback operation is required")
        result = super().command("camera" if role=="executor" else role, data)
        if role=="executor" and data["action"]=="check":
            self.heartbeat["camera"] = time.monotonic()
        if data["action"]=="next" and result and result["kind"] in ("execute","candidate"):
            result["goal"] = self.ledger.goal(result["operation_id"])
        return result


def _start_lock_http(ledger):
    port_raw = os.getenv("EDGE_MOTION_LOCK_PORT", "8096").strip()
    if port_raw == "0":
        return None

    class LockHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, code, payload):
            raw = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path != "/lock-status":
                return self._reply(404, {"error": "not_found"})
            self._reply(200, ledger.operator_lock_info())

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2048:
                    return self._reply(413, {"error": "invalid_payload_size"})
                body = json.loads(self.rfile.read(size))
                if self.path == "/operator-lock":
                    res = ledger.set_operator_lock(str(body["task_id"]), str(body.get("operation_id", "")),
                                                   str(body.get("reason", "operator_assist")))
                    return self._reply(200, res)
                if self.path == "/operator-zone-clear":
                    res = ledger.clear_operator_lock(str(body["task_id"]), int(body["confirmed_at_ns"]))
                    return self._reply(200, res)
                if self.path == "/operator-rearm":
                    if body.get("confirmed") is not True:
                        return self._reply(422, {"error": "explicit_rearm_confirmation_required"})
                    res = ledger.rearm_hardware_guard(body["task_id"], int(body["confirmed_at_ns"]), body["operation_id"])
                    return self._reply(200 if res["rearmed"] else 409, res)
                return self._reply(404, {"error": "not_found"})
            except Exception as exc:
                return self._reply(422, {"error": str(exc)[:200]})

    bind_host = os.getenv("EDGE_CALIBRATION_HTTP_BIND", "0.0.0.0")
    srv = ThreadingHTTPServer((bind_host, int(port_raw)), LockHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("role",choices=("controller","executor","verifier","guard"))
    role=parser.parse_args().role
    guard_site()
    if role != "controller":
        from navigation.view_motion_actors import run
        return run(role)
    state=Path("/state")
    site=deploy_profile()
    ledger=ViewLedger(state, Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    lock_srv = None
    try:
        with deployment_owner(state):
            ledger.install(site, owner_locked=True)
        lock_srv = _start_lock_http(ledger)
        asyncio.run(serve(ViewController(ledger,site),Path("/sockets"),state,state))
    finally:
        if lock_srv is not None:
            lock_srv.shutdown()
        ledger.close()


if __name__ == "__main__":
    main()
