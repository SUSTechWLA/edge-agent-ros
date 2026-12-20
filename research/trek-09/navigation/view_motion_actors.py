"""Separate velocity arbiter, odometry executor and independent world-pose witness for a local deployment."""
from collections import deque
import json
import math
import os
from pathlib import Path
import re
import signal
import threading
import time
import uuid

from urllib.request import urlopen
from edge_contracts.soft_transport import SoftError, request_at
from edge_contracts.spatial_facts import rotation
from navigation.planar_pose import wrap_yaw
from navigation import target_tracking
from navigation.view_motion_site import (
    CONTROL, OPERATOR_LOCK_FILE, SENSORS, absolute_goal, deploy_profile, guard_site, is_hardware_site,
    motion_limits, rearm_request_active, reverse_limit, sensors_path, stop_marker_generation, write_guard_record,
)
from navigation.wheel_gyro_odometry import WheelGyroOdometry

# Set by SIGTERM/SIGINT; loops exit and their finally blocks still publish zero velocity on a live context.
STOPPING = threading.Event()


def pose(p):
    q = p.orientation
    return (p.position.x, p.position.y, math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z)))


def stamp(h):
    return h.sec*1_000_000_000 + (h.nanosec if hasattr(h,"nanosec") else h.nsec)


class Poses:
    def __init__(self):
        self.rows = deque(maxlen=16000)

    def put(self, ns, xyz):
        if ns <= 0 or not all(math.isfinite(n) for n in xyz):
            return
        if self.rows and ns < self.rows[-1][0]:
            self.rows.clear()
        if not self.rows or ns != self.rows[-1][0]:
            self.rows.append((ns,time.monotonic_ns(),xyz))

    def anchor(self, ns):
        rows = list(self.rows)
        a = next((r for r in reversed(rows) if r[0] <= ns),None)
        b = next((r for r in rows if r[0] >= ns),None)
        if not a or not b or b[0]-a[0] > 400_000_000:
            raise ValueError("source_pose_window_unavailable")
        if math.dist(a[2][:2],b[2][:2]) > .018 or abs(wrap_yaw(a[2][2]-b[2][2])) > .025:
            raise ValueError("source_pose_not_stationary")
        return a[2]

    def fresh(self):
        return bool(self.rows and time.monotonic_ns()-self.rows[-1][1] < 1_500_000_000)

    def stationary(self, after_ns, *, sensor_clock_id="gazebo_sim"):
        quiet_ns = round(CONTROL["stationary_seconds"]*1e9)
        if not self.fresh():
            return None
        rows = list(self.rows)
        last = rows[-1]
        start = next((i for i in range(len(rows)-2,-1,-1) if last[1]-rows[i][1] >= quiet_ns
                      and last[0]-rows[i][0] >= quiet_ns),None)
        if start is None or rows[start][1] <= after_ns:
            return None
        data = rows[start:]
        speeds = []
        turns = []
        for a,b in zip(data,data[1:]):
            dt = (b[0]-a[0])*1e-9
            speeds.append(math.dist(a[2][:2],b[2][:2])/dt)
            turns.append(abs(wrap_yaw(a[2][2]-b[2][2]))/dt)
        if max(speeds) >= .025 or max(turns) >= .05:
            return None
        return dict(first_ns=data[0][1],last_ns=data[-1][1],sample_count=len(data),
                    sensor_stamp_ns=data[-1][0],sensor_clock_id=sensor_clock_id,
                    max_linear_mps=max(speeds),max_angular_radps=max(turns),stop_pose=list(data[-1][2]))


def hardware_motion_params(hw_site):
    """Commissioned deadband-overcoming floors for real wheeled chassis; zero-floor defaults for sim."""
    if not hw_site:
        return dict(min_linear_mps=0., min_angular_radps=0., arrive_dist_m=.030, arrive_yaw_rad=.016)
    limits = CONTROL["command_limits"]
    return dict(
        min_linear_mps=min(limits["forward_mps"], 0.055),
        min_angular_radps=min(limits["yaw_radps"], 0.060),
        arrive_dist_m=0.045,
        arrive_yaw_rad=0.025,
    )


def ramp_twist(prev_vw, target_vw, dt, *, max_lin_accel=0.35, max_ang_accel=0.80):
    """Apply bounded trapezoidal acceleration slew-rate limiting for smooth chassis actuation."""
    dt_clamped = max(0.005, min(0.25, float(dt)))
    pv, pw = float(prev_vw[0]), float(prev_vw[1])
    tv, tw = float(target_vw[0]), float(target_vw[1])
    dv_max = float(max_lin_accel) * dt_clamped
    dw_max = float(max_ang_accel) * dt_clamped
    nv = max(pv - dv_max * 1.4, min(pv + dv_max, tv))
    nw = max(pw - dw_max * 1.4, min(pw + dw_max, tw))
    return nv, nw


def command_to_goal(current, goal, stage, *, reverse_mps=0., min_linear_mps=0., min_angular_radps=0.,
                    arrive_dist_m=.030, arrive_yaw_rad=.016, limits=None):
    x,y,yaw = current
    dx,dy = goal[0]-x,goal[1]-y
    distance = math.hypot(dx,dy)
    heading = wrap_yaw(math.atan2(dy,dx)-yaw + (math.pi if reverse_mps else 0.))
    if stage != "final" and distance <= arrive_dist_m:
        stage = "final"
    if stage == "pivot" and abs(heading) < .06:
        stage = "drive"
    if stage == "drive" and abs(heading) > .48:
        stage = "pivot"
    err = wrap_yaw(goal[2]-yaw) if stage == "final" else heading
    if stage == "final" and abs(err) < arrive_yaw_rad:
        return 0.,0.,"arrived"
    limits = limits or CONTROL["command_limits"]
    omega_mag = min(limits["yaw_radps"], max(min_angular_radps, 1.5 * abs(err)))
    omega = math.copysign(omega_mag, err) if abs(err) > 1e-6 else 0.
    max_v = reverse_mps if reverse_mps else limits["forward_mps"]
    cos_scale = max(0., math.cos(heading)) ** 2 if stage == "drive" else 0.
    speed_mag = max(min_linear_mps, min(max_v, .75 * distance) * cos_scale)
    speed = -speed_mag if reverse_mps else speed_mag
    return speed if stage == "drive" else 0., omega, stage


def scan_clear(scan, v, w):
    if scan is None or len(scan.ranges) < 90 or abs(scan.angle_increment)*(len(scan.ranges)-1) < 6.15:
        return False
    observed_any = False
    for i,distance in enumerate(scan.ranges):
        angle = scan.angle_min+i*scan.angle_increment
        if math.isnan(distance):
            if abs(w) > .001:
                return False
            if v > 0 and math.cos(angle) >= -.05:
                return False
            if v < 0 and math.cos(angle) <= .05:
                return False
            continue
        if distance <= 0 or distance < scan.range_min:
            return False
        observed_any = True
        if not math.isfinite(distance):
            continue
        x,y = distance*math.cos(angle),distance*math.sin(angle)
        if abs(w) > .001 and distance < .287+.085:
            return False
        if v > 0 and -.234 < x < .234+.10+.55*v and abs(y) < .166+.085:
            return False
        if v < 0 and -.234-.10-.55*abs(v) < x < .234 and abs(y) < .166+.085:
            return False
    return observed_any


def poll_hmi_takeover(url):
    """Query LingAo web remote HMI status when configured. Returns ('ok'|'takeover'|'estop'|'unreachable')."""
    if not url:
        return "unreachable"
    try:
        with urlopen(url, timeout=0.35) as resp:
            data = json.loads(resp.read(16384))
        takeover = data.get("takeover") or {}
        control = data.get("control") or {}
        if takeover.get("estop") is True:
            return "estop"
        if takeover.get("active") is True or control.get("active") is True:
            return "takeover"
        flags = (takeover.get("active"), takeover.get("estop"), control.get("active"))
        return "ok" if data.get("ok") is True and all(flag is False for flag in flags) else "unreachable"
    except Exception:
        return "unreachable"


def hardware_command_route_ready(node, proposal_topic):
    """Check the commissioned owners at the physical output, including manual stop."""
    def endpoints(key, *, publishers):
        spec = CONTROL[key]
        query = node.get_publishers_info_by_topic if publishers else node.get_subscriptions_info_by_topic
        return [(ep.node_name, ep.node_namespace, ep.topic_type) for ep in query(spec["topic"])]

    def owner(key, name):
        return (name, "/", CONTROL[key]["type"])

    selected_subs = endpoints("selected", publishers=False)
    command_subs = endpoints("command", publishers=False)
    raw_writers = endpoints("command", publishers=True)
    own_writer = owner("command", "lingao_cal_body_arbiter")
    proposal_subs = node.get_subscriptions_info_by_topic(proposal_topic)
    return (
        raw_writers.count(own_writer) == 1
        and all(ep in (own_writer, owner("command", "lingao_mqtt_bridge")) for ep in raw_writers)
        and owner("command", "vehicle_mode_mux") in command_subs
        and endpoints("selected", publishers=True) == [owner("selected", "vehicle_mode_mux")]
        and owner("selected", "vehicle_web_remote") in selected_subs
        and endpoints("safe", publishers=True) == [owner("safe", "vehicle_web_remote")]
        and owner("safe", "lingao_base_driver") in endpoints("safe", publishers=False)
        and owner("stop", "vehicle_web_remote") in endpoints("stop", publishers=False)
        and owner("command", "lingao_base_driver") not in command_subs + selected_subs
        and all(ep.node_name != "lingao_base_driver" for ep in proposal_subs)
    )


def native_outputs_fresh(observed, now):
    for channel in ("selected", "safe"):
        sample = observed.get(channel)
        if not sample or not 0 <= now - sample[0] <= .35:
            return False
        twist = sample[1]
        if not all(math.isfinite(v) for axis in (twist.linear, twist.angular) for v in (axis.x, axis.y, axis.z)):
            return False
    return True


def observed_zero_marker(observed, since):
    for channel in ("selected", "safe"):
        received, twist = observed[channel]
        if (received <= since or math.copysign(1., twist.linear.x) > 0
                or any(v != 0. for axis in (twist.linear, twist.angular) for v in (axis.x, axis.y, axis.z))):
            return False
    return True


class HardwareGuardDeadman:
    """The executor can still latch the native stop if the velocity arbiter disappears."""
    def __init__(self, stop):
        self.stop = stop
        self.armed = False
        self.tripped = False
        self.lock = threading.Lock()

    def publish_motion(self, publish):
        with self.lock:
            if self.tripped:
                raise ValueError("independent_clearance_unavailable")
            self.armed = True
            publish()

    def check(self, guard, now):
        if self.armed and (now - guard.get("received", 0.) > 1.2
                           or guard.get("state") not in ("ready", "blocked")):
            self.trip()

    def trip(self):
        with self.lock:
            if self.armed:
                self.tripped = True
                self.stop()
                self.armed = False


class HardwareRearmWitness:
    def __init__(self):
        self.windows = {}
        self.wheel_anchor = None
        self.wheel_stamp = 0
        self.handled = None

    def match(self, channel, now, valid):
        if not valid:
            self.windows.pop(channel, None)
            return
        start, previous = self.windows.get(channel, (now, now))
        self.windows[channel] = (start if 0 <= now - previous <= .35 else now, now)

    def output(self, channel, now, msg):
        self.match(channel, now, all(v == 0. for axis in (msg.linear, msg.angular) for v in (axis.x, axis.y, axis.z)))

    def odom(self, now, msg):
        source_ns = stamp(msg.header.stamp)
        p = msg.pose.pose
        xyz_yaw = pose(p)
        v, w = msg.twist.twist.linear, msg.twist.twist.angular
        q = p.orientation
        valid = (msg.header.frame_id == CONTROL["odometry"]["parent_frame"]
                 and msg.child_frame_id == CONTROL["odometry"]["child_frame"]
                 and 0 <= time.time_ns() - source_ns <= 350_000_000
                 and all(math.isfinite(x) for x in xyz_yaw)
                 and .98 <= q.x*q.x + q.y*q.y + q.z*q.z + q.w*q.w <= 1.02
                 and math.hypot(v.x,v.y,v.z) <= .003 and math.hypot(w.x,w.y,w.z) <= .015)
        if (not valid or not 0 < source_ns - self.wheel_stamp <= 350_000_000 or self.wheel_anchor is None
                or math.dist(self.wheel_anchor[:2],xyz_yaw[:2]) > .0015
                or abs(wrap_yaw(xyz_yaw[2]-self.wheel_anchor[2])) > .006):
            self.wheel_anchor = xyz_yaw if valid else None
            self.windows.pop("wheels", None)
        self.wheel_stamp = source_ns
        self.match("wheels", now, valid)

    def handle(self, latch, now, *, hmi, route_ok, wheel_owner, proposal_zero, require_task=False):
        pending = latch.parent / "rearm-request.json"
        try:
            req = json.loads(pending.read_bytes())
        except FileNotFoundError:
            return False
        if (req == self.handled or not isinstance(req, dict) or not re.fullmatch(r"[0-9a-f]{64}",str(req.get("key","")))
                or type(req.get("requested_ns")) is not int or not rearm_request_active(req)):
            return False
        self.handled = req
        quiet = float(CONTROL["stationary_seconds"])
        reasons = []
        if require_task and not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", str(req.get("task_id") or "")):
            reasons.append("survey_task_identity_required")
        if OPERATOR_LOCK_FILE.exists():
            reasons.append("operator_in_zone")
        if hmi != "ok":
            reasons.append("native_hmi_" + hmi)
        if not route_ok or not wheel_owner:
            reasons.append("native_route_or_odometry_owner_unavailable")
        if not proposal_zero:
            reasons.append("nonzero_proposal")
        if req.get("stop_generation") != stop_marker_generation(latch):
            reasons.append("stop_generation_changed")
        for channel in ("selected", "safe", "wheels", "released"):
            start, latest = self.windows.get(channel, (now, 0.))
            if not (now-start >= quiet and 0 <= now-latest <= .35):
                reasons.append(channel + "_stationarity_window_missing")
        consumed = latch.parent / ("rearmed-" + req["key"])
        if consumed.exists():
            reasons.append("recovery_operation_already_consumed")
        if not reasons:
            if latch.exists():
                # Atomic durable receipt: a retry cannot clear a subsequently created stop marker.
                latch.replace(consumed)
            else:
                consumed.touch(exist_ok=False)
        write_guard_record(latch.parent / "rearm-response.json",
                           {**req, "rearmed": not reasons, "reason": ",".join(reasons) or "guard_rearmed"})
        return not reasons


def run_hardware_guard():
    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String
    from rclpy.qos import qos_profile_sensor_data

    sensors = json.loads(sensors_path().read_bytes())
    cap_nav = sensors.get("capture_navigation") or {}
    scan_topic = cap_nav.get("perimeter_scan_topic", "/fixed/perimeter_scan")
    owner_mode = os.getenv("EDGE_HW_MOTION_OWNER", "calibration")
    if owner_mode not in ("calibration", "survey"):
        raise RuntimeError("unrecognized hardware motion owner")
    survey = None
    proposal_topic = "/edge/calibration/cmd_vel_proposal"
    if owner_mode == "survey":
        from ros_adapter import guarded_survey
        survey = guarded_survey.SurveyGuard()
        proposal_topic = guarded_survey.PROPOSAL
    out_cmd_topic = os.getenv("EDGE_CAL_HW_CMD_TOPIC", CONTROL["command"]["topic"])
    if out_cmd_topic != CONTROL["command"]["topic"]:
        raise RuntimeError("mobile calibration requires the commissioned /cmd_vel arbitration input")
    hmi_url = os.getenv("EDGE_CAL_HMI_STATUS_URL", "").strip()
    node = rclpy.create_node("lingao_cal_body_arbiter")
    cmd_pub = node.create_publisher(Twist, out_cmd_topic, 1)
    stop_pub = node.create_publisher(String, CONTROL["stop"]["topic"], 10)
    status = node.create_publisher(String, "/fixed/motion_guard", 1)
    latch = Path("/guard-state/software_stop")
    limits = motion_limits(sensors.get("view_tracking", {}))
    reverse_mps = reverse_limit(sensors.get("view_tracking", {}))
    last = {"software_stop": latch.exists(), "hmi": "unreachable", "hmi_ts": 0.0}
    witness = HardwareRearmWitness()
    require_startup_stop = survey is not None
    if require_startup_stop:
        latch.touch(exist_ok=True)
        last["software_stop"] = True

    def receive(key, data):
        now = time.monotonic()
        last[key] = (now, data)
        if key in ("selected", "safe"):
            witness.output(key, now, data)

    def stop(msg):
        if msg.data.strip().lower() == CONTROL["stop"]["latch_value"]:
            last["software_stop"] = True
            if latch.parent.is_dir():
                latch.touch(exist_ok=True)

    def wheel(msg):
        now = time.monotonic()
        witness.odom(now, msg)
        if survey is not None and (msg.header.frame_id, msg.child_frame_id) == (
                CONTROL["odometry"]["parent_frame"], CONTROL["odometry"]["child_frame"]):
            last["wheel_ns"] = stamp(msg.header.stamp)

    if survey is None:
        node.create_subscription(Twist, proposal_topic, lambda x: receive("cmd", x), 1)
    else:
        node.create_subscription(String, proposal_topic, lambda x: survey.receive_stamped(x.data, time.monotonic(), time.time_ns()), 1)
        node.create_subscription(String, guarded_survey.BODY_STATE,
                                 lambda x, info: survey.observe_dds("state", x.data, info, time.monotonic(), time.time_ns()), 1)
        node.create_subscription(String, guarded_survey.HEARTBEAT,
                                 lambda x, info: survey.observe_dds("operation", x.data, info, time.monotonic(), time.time_ns()),
                                 qos_profile_sensor_data)
    node.create_subscription(String, CONTROL["stop"]["topic"], stop, 10)
    node.create_subscription(LaserScan, scan_topic, lambda x: receive("scan", x), qos_profile_sensor_data)
    node.create_subscription(Odometry, CONTROL["odometry"]["topic"], wheel, qos_profile_sensor_data)
    for channel in ("selected", "safe"):
        node.create_subscription(Twist, CONTROL[channel]["topic"], lambda msg, key=channel: receive(key, msg),
                                 qos_profile_sensor_data)

    def relay(v, w):
        msg = Twist()
        msg.linear.x, msg.angular.z = float(v), float(w)
        cmd_pub.publish(msg)

    forwarded_motion = False
    marker_since = None
    marker_verified = False
    try:
        while rclpy.ok() and not STOPPING.is_set():
            rclpy.spin_once(node, timeout_sec=.019)
            for _ in range(7):
                rclpy.spin_once(node, timeout_sec=0.)
            now = time.monotonic()
            if hmi_url and now - last["hmi_ts"] >= 0.4:
                last["hmi"] = poll_hmi_takeover(hmi_url)
                last["hmi_ts"] = now
                if last["hmi"] in ("takeover", "estop"):
                    last["software_stop"] = True
                    stop_pub.publish(String(data=CONTROL["stop"]["latch_value"]))
                    if latch.parent.is_dir():
                        latch.touch(exist_ok=True)
            now = time.monotonic()
            op_locked = OPERATOR_LOCK_FILE.exists()
            if survey is not None and survey.task and op_locked:
                survey.task = None
                survey.proposal = None
                last["software_stop"] = True
                latch.touch(exist_ok=True)
                stop_pub.publish(String(data=CONTROL["stop"]["latch_value"]))
            cmd_ns, cmd = last.get("cmd", (0., None))
            scan_ns, scan = last.get("scan", (0., None))
            writers = node.get_publishers_info_by_topic(proposal_topic)
            interlocks = (latch.parent.is_dir() and last["hmi"] == "ok" and hardware_command_route_ready(node, proposal_topic)
                          and native_outputs_fresh(last, now))
            if survey is not None:
                if require_startup_stop:
                    if last["hmi"] == "estop":
                        require_startup_stop = False
                    else:
                        stop_pub.publish(String(data=CONTROL["stop"]["latch_value"]))
                interlocks = (interlocks and not require_startup_stop and guarded_survey.survey_graph_ready(node)
                              and survey.lease is not None and now - survey.lease_at <= guarded_survey.STALE_S
                              and scan is not None and 0 <= time.time_ns()-stamp(scan.header.stamp) <= 350_000_000
                              and 0 <= time.time_ns()-last.get("wheel_ns", 0) <= 350_000_000)
            witness.match("released", now, last["hmi"] == "ok")
            if (latch.parent / "rearm-request.json").exists():
                odom_writers = node.get_publishers_info_by_topic(CONTROL["odometry"]["topic"])
                wheel_owner = [(ep.node_name, ep.node_namespace, ep.topic_type) for ep in odom_writers] == [
                    ("lingao_base_driver", "/", CONTROL["odometry"]["type"])]
                proposal_zero = (cmd is None or now-cmd_ns > .35 or
                                 all(v == 0. for axis in (cmd.linear,cmd.angular) for v in (axis.x,axis.y,axis.z)))
                if survey is not None:
                    proposal_zero = survey.idle(now) and not any(survey.velocity(now))
                if witness.handle(latch, now, hmi=last["hmi"], route_ok=interlocks, wheel_owner=wheel_owner,
                                  proposal_zero=proposal_zero, require_task=survey is not None):
                    last["software_stop"] = False
                    marker_since, marker_verified = None, False
                    if survey is not None:
                        survey.task = witness.handled.get("task_id")
                        survey.proposal = None
            if forwarded_motion and (not interlocks or (survey is not None and survey.expired(now))):
                last["software_stop"] = True
                stop_pub.publish(String(data=CONTROL["stop"]["latch_value"]))
                if latch.parent.is_dir():
                    latch.touch(exist_ok=True)
            expected_writer = "edge_adapter_wheeled" if survey is not None else "fixed_view_executor"
            eligible = (not last.get("software_stop") and not op_locked and interlocks
                        and (survey is None or bool(survey.task))
                        and len(writers) == 1 and writers[0].node_name == expected_writer
                        and writers[0].node_namespace == "/" and now - scan_ns < 1.0)
            if not eligible:
                marker_since = None
                marker_verified = False
            elif marker_since is None:
                marker_since = now
            elif not marker_verified:
                marker_verified = observed_zero_marker(last, marker_since)
            ready = eligible and marker_verified
            v, w = (cmd.linear.x, cmd.angular.z) if cmd and now - cmd_ns < .35 else (0., 0.)
            if survey is not None:
                v, w = survey.velocity(now)
            if not ready or not math.isfinite(v + w) or not -reverse_mps <= v <= limits["forward_mps"] or abs(w) > limits["yaw_radps"]:
                v, w = 0., 0.
            clear = scan_clear(scan, v, w)
            # Commissioning uses IEEE negative zero to identify this writer through both native stages.
            if eligible and not marker_verified:
                relay(-0., 0.)
            else:
                relay(v if clear else 0., w if clear else 0.)
            forwarded_motion = clear and bool(v or w)
            state_label = (
                last["hmi"] if last["hmi"] in ("takeover", "estop") else
                "interlock_unavailable" if not interlocks else
                "operator_locked" if op_locked else
                "ready" if ready and clear else "blocked"
            )
            status.publish(String(data=state_label))
            time.sleep(.035)
    finally:
        if forwarded_motion or last.get("software_stop") or last.get("hmi") in ("takeover", "estop"):
            stop_pub.publish(String(data=CONTROL["stop"]["latch_value"]))
        for _ in range(4):
            relay(0., 0.)
            time.sleep(.03)
        node.destroy_node()


def run_guard():
    if is_hardware_site():
        return run_hardware_guard()
    import rclpy
    from geometry_msgs.msg import Twist
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String
    from gz.transport13 import Node
    from gz.msgs10.twist_pb2 import Twist as GazeboTwist
    from rclpy.qos import qos_profile_sensor_data
    node = rclpy.create_node("fixed_body_arbiter")
    gz = Node()
    motor = gz.advertise("/model/lingao/cmd_vel",GazeboTwist)
    selected = node.create_publisher(Twist,CONTROL["selected"]["topic"],1)
    safe = node.create_publisher(Twist,CONTROL["safe"]["topic"],1)
    status = node.create_publisher(String,"/fixed/motion_guard",1)
    latch = Path("/guard-state/software_stop")
    sim_tracking = json.loads(SENSORS.read_bytes()).get("view_tracking", {})
    limits = motion_limits(sim_tracking)
    reverse_mps = reverse_limit(sim_tracking)
    last = {"software_stop":latch.exists()}
    def receive(key, data):
        last[key] = (time.monotonic(),data)
    def stop(msg):
        if msg.data.strip().lower() == CONTROL["stop"]["latch_value"]:
            last["software_stop"] = True
            latch.touch(exist_ok=True)
    node.create_subscription(Twist,CONTROL["command"]["topic"],lambda x:receive("cmd",x),1)
    node.create_subscription(String,CONTROL["stop"]["topic"],stop,10)
    node.create_subscription(LaserScan,"/fixed/perimeter_scan",lambda x:receive("scan",x),qos_profile_sensor_data)
    def relay(v,w):
        msg=Twist()
        msg.linear.x,msg.angular.z = float(v),float(w)
        safe.publish(msg)
        out = GazeboTwist()
        out.linear.x,out.angular.z = float(v),float(w)
        motor.publish(out)
    try:
        while rclpy.ok() and not STOPPING.is_set():
            rclpy.spin_once(node,timeout_sec=.019)
            now = time.monotonic()
            cmd_ns, cmd = last.get("cmd",(0.,None))
            scan_ns,scan = last.get("scan",(0.,None))
            writers = node.get_publishers_info_by_topic(CONTROL["command"]["topic"])
            op_locked = OPERATOR_LOCK_FILE.exists()
            ready = (not last.get("software_stop") and not op_locked and len(writers)==1
                     and writers[0].node_name == "fixed_view_executor" and now-scan_ns < 1.2)
            v,w = (cmd.linear.x,cmd.angular.z) if cmd and now-cmd_ns < .35 else (0.,0.)
            if not ready or not math.isfinite(v+w) or not -reverse_mps <= v <= limits["forward_mps"] or abs(w) > limits["yaw_radps"]:
                v,w=0.,0.
            proposal = Twist()
            proposal.linear.x,proposal.angular.z = v,w
            selected.publish(proposal)
            clear = scan_clear(scan,v,w)
            relay(v if clear else 0., w if clear else 0.)
            msg = String()
            msg.data = "operator_locked" if op_locked else ("ready" if ready and clear else "blocked")
            status.publish(msg)
            time.sleep(.035)
    finally:
        for _ in range(4):
            relay(0.,0.)
            time.sleep(.03)
        node.destroy_node()


def run(role):
    import rclpy
    from rclpy.signals import SignalHandlerOptions
    guard_site()
    # rclpy's own SIGTERM handler invalidates the context before finally can publish the zero command.
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: STOPPING.set())
    if role == "guard":
        try:
            return run_guard()
        finally:
            rclpy.try_shutdown()  # SIGTERM may already have shut the context down
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from std_msgs.msg import String
    from rclpy.qos import qos_profile_sensor_data
    guard, vision = {}, {}
    node = rclpy.create_node("fixed_view_" + role)
    poses = Poses()
    hw_site = is_hardware_site()
    deadman = None
    sensors = json.loads(sensors_path().read_bytes())
    clock_domain = sensors["clock_domain"] if hw_site else "gazebo_sim"
    if role == "executor":
        from sensor_msgs.msg import Imu
        tracking = sensors.get("view_tracking")
        exec_limits = motion_limits(tracking or {})
        reverse_mps = reverse_limit(tracking or {})
        imu=sensors["imu"]
        mount=sensors["extrinsics"]["imu"]
        if (mount["parent_frame"]!=sensors["base_frame"] or mount["child_frame"]!=imu["frame"]
                or mount["serial"]!=imu["serial"] or mount["robot_id"]!=sensors["robot_id"] or not mount["reference"]):
            raise ValueError("uncommissioned_imu_mount")
        gyro_z=rotation(mount["translation_m"],mount["rotation_xyzw"])[2][:3]
        origin = uuid.uuid4().hex
        boot_pose_topic = (sensors.get("capture_navigation") or {}).get("boot_pose_topic", "/fixed/capture/boot_pose")
        pose_pub = node.create_publisher(String,boot_pose_topic,qos_profile_sensor_data)
        def publish_pose(ns, xyz):
            poses.put(ns,xyz)
            x,y,yaw = xyz
            pose_pub.publish(String(data=json.dumps(dict(frame="boot_odom",epoch=f"{origin}:{fusion.epoch}",
                stamp_ns=ns,position_m=[x,y,0.],orientation_xyzw=[0.,0.,math.sin(yaw/2),math.cos(yaw/2)],
                yaw_rad=yaw))))
        def reset_observations():
            poses.rows.clear()
            vision.clear()
        fusion=WheelGyroOdometry(publish_pose,reset_observations)
        cmd_topic = "/edge/calibration/cmd_vel_proposal" if hw_site else CONTROL["command"]["topic"]
        pub=node.create_publisher(Twist,cmd_topic,1)
        if hw_site:
            native_stop = node.create_publisher(String, CONTROL["stop"]["topic"], 10)
            deadman = HardwareGuardDeadman(lambda: native_stop.publish(String(data=CONTROL["stop"]["latch_value"])))
            node.create_timer(.05, lambda: deadman.check(guard, time.monotonic()))
        def odom(msg):
            if (msg.header.frame_id == CONTROL["odometry"]["parent_frame"]
                    and msg.child_frame_id == CONTROL["odometry"]["child_frame"]):
                fusion.push("wheel",stamp(msg.header.stamp),msg.twist.twist.linear.x)
        def gyro(msg):
            if msg.header.frame_id==imu["frame"] and msg.angular_velocity_covariance[0] >= 0:
                v=msg.angular_velocity
                fusion.push("gyro",stamp(msg.header.stamp),sum(c*w for c,w in zip(gyro_z,(v.x,v.y,v.z))))
        def readiness(msg):
            if hw_site:
                writers = node.get_publishers_info_by_topic("/fixed/motion_guard")
                if len(writers) != 1 or writers[0].node_name != "lingao_cal_body_arbiter":
                    guard.clear()
                    return
            guard.update(state=msg.data,received=time.monotonic())
        node.create_subscription(Odometry,CONTROL["odometry"]["topic"],odom,qos_profile_sensor_data)
        node.create_subscription(Imu,imu["topic"],gyro,qos_profile_sensor_data)
        node.create_subscription(String,"/fixed/motion_guard",readiness,1)
        if tracking:
            def see(msg):
                try:
                    writers = node.get_publishers_info_by_topic(tracking["topic"])
                    if len(writers) != 1 or writers[0].node_name != "edge_target_track":
                        return
                    row = target_tracking.observation(msg.data, sensors["camera"]["frame"], tracking["target"])
                    prev = vision.get("stamp_ns", 0)
                    if row["stamp_ns"] > prev or row["stamp_ns"] + 1_000_000_000 < prev:
                        vision.update(row=row, stamp_ns=row["stamp_ns"], receipt=time.monotonic())
                except (ValueError, TypeError):
                    return
            node.create_subscription(String,tracking["topic"],see,qos_profile_sensor_data)
        cmd_state = {"vw": (0., 0.), "mono": time.monotonic()}
        def speed(v,w,*,immediate=False):
            now_m = time.monotonic()
            if immediate or (v == 0. and w == 0.):
                rv, rw = float(v), float(w)
            else:
                rv, rw = ramp_twist(cmd_state["vw"], (v, w), now_m - cmd_state["mono"])
            cmd_state["vw"] = (rv, rw)
            cmd_state["mono"] = now_m
            val=Twist()
            val.linear.x,val.angular.z=float(rv),float(rw)
            if deadman and (rv or rw):
                deadman.publish_motion(lambda: pub.publish(val))
            else:
                pub.publish(val)
    elif hw_site:
        def hw_odom_witness(msg):
            if (msg.header.frame_id == CONTROL["odometry"]["parent_frame"]
                    and msg.child_frame_id == CONTROL["odometry"]["child_frame"]):
                poses.put(stamp(msg.header.stamp), pose(msg.pose.pose))
        node.create_subscription(Odometry, CONTROL["odometry"]["topic"], hw_odom_witness, qos_profile_sensor_data)
    else:
        from gz.transport13 import Node as Gazebo
        from gz.msgs10.pose_v_pb2 import Pose_V
        gz=Gazebo()
        def world(msg):
            p=next((p for p in msg.pose if p.name=="lingao"),None)
            if p is not None:
                poses.put(stamp(msg.header.stamp),pose(p))
        if not gz.subscribe(Pose_V,"/world/fixed_calibration/dynamic_pose/info",world):
            raise RuntimeError("world witness unavailable")
    site=deploy_profile()
    instance = role+"-"+uuid.uuid4().hex
    def request(action,**fields):
        return request_at("/run/view/physical.sock",action,instance_id=instance,**fields)
    active, last_poll, start_ns, attach_deadline = None, 0., 0, None
    spinner=threading.Thread(target=rclpy.spin,args=(node,),daemon=True)
    spinner.start()
    try:
        while rclpy.ok() and not STOPPING.is_set():
            now = time.monotonic()
            if active is None and now-last_poll > .18 and poses.fresh():
                last_poll=now
                if not os.path.exists("/run/view/physical.sock"):
                    continue
                try:
                    work = request("next",binding=site["pin"]["binding"])
                    attach_deadline = None
                except SoftError as exc:
                    # After a restart the controller hands over this idle slot only once the earlier process
                    # has been silent for a health window. Wait for that bounded handover, then fail visibly.
                    if exc.code != "plugin.fence_rejected" or str(exc) != "different process incarnation":
                        raise
                    attach_deadline = attach_deadline or now + 2*site["health_ttl_ms"]/1000 + 5
                    if now > attach_deadline:
                        raise
                    time.sleep(.5)
                    continue
                except (OSError, RuntimeError) as exc:
                    if not os.path.exists("/run/view/physical.sock"):
                        time.sleep(.2)
                        continue
                    raise
                if work and work["kind"] in ("execute","candidate"):
                    active=work
                    stage="pivot"
                    start_ns=time.monotonic_ns()
                    print(role,work["operation_id"],work["kind"],flush=True)
            if active:
                lease, goal = active["lease"], active["goal"]
                try:
                    if now-start_ns/1e9 > 395 or not poses.fresh():
                        raise ValueError("motion_observation_or_time_budget")
                    anchor = poses.anchor(goal["stamp_ns"])
                    target = absolute_goal(anchor, goal["translation_heading"])
                    if role=="executor":
                        if deadman and deadman.tripped:
                            raise ValueError("independent_clearance_unavailable")
                        if active.setdefault("localization_epoch",fusion.epoch) != fusion.epoch:
                            raise ValueError("source_localization_epoch_changed")
                        if goal.get("origin_epoch", f"{origin}:{fusion.epoch}") != f"{origin}:{fusion.epoch}":
                            raise ValueError("source_boot_origin_changed")
                        request("check",lease=lease)
                        if stage=="pivot" and "checked_source" not in active:
                            current = poses.rows[-1][2]
                            if math.dist(current[:2],anchor[:2]) > .035 or abs(wrap_yaw(current[2]-anchor[2])) > .035:
                                raise ValueError("source_pose_has_changed")
                            active["checked_source"]=True
                        if guard.get("state") in ("takeover", "estop"):
                            raise ValueError("manual_takeover")
                        if now-guard.get("received",0)>1.2 or guard.get("state") not in ("ready", "blocked"):
                            raise ValueError("independent_clearance_unavailable")
                        if guard.get("state") == "blocked":
                            speed(0., 0.)
                            # Yield safely to transient dynamic obstacles (e.g. passersby) and auto-resume once clear.
                            block_budget_s = 15.0 if hw_site else 3.0
                            if now - active.setdefault("guard_blocked_since", now) > block_budget_s:
                                raise ValueError("independent_clearance_unavailable")
                            time.sleep(.045)
                            continue
                        active.pop("guard_blocked_since", None)
                        if stage!="arrived":
                            row = vision.get("row")
                            fresh_track = bool(
                                tracking and target_tracking.ready(
                                    row, now-vision.get("receipt",0.),
                                    poses.rows[-1][0], goal["stamp_ns"],
                                )
                                and active.get("tracking_provider", row["provider"]) == row["provider"]
                            )
                            edge_clipped = bool(
                                fresh_track and min(*row["box"][:2], 1-row["box"][2], 1-row["box"][3]) < .018
                            )
                            if tracking and (not fresh_track or edge_clipped):
                                if edge_clipped:
                                    # Pure in-place micro-yaw re-centering brings a clipped board back inside frame
                                    # instead of freezing dead until the 12 s tracking timeout fires.
                                    cx = 0.5 * (float(row["box"][0]) + float(row["box"][2]))
                                    recenter_w = max(-0.10, min(0.10, (0.5 - cx) * 0.45))
                                    if abs(recenter_w) < 0.03:
                                        recenter_w = 0.04 if cx < 0.5 else -0.04
                                    speed(0., recenter_w)
                                else:
                                    speed(0.,0.)
                                track_budget_s = 12.0 if hw_site else 3.0
                                if now-active.setdefault("tracking_paused",now) > track_budget_s:
                                    raise ValueError("target_tracking_lost")
                                time.sleep(.045)
                                continue
                            active.pop("tracking_paused",None)
                            v,w,stage=command_to_goal(
                                poses.rows[-1][2], target, stage,
                                reverse_mps=reverse_mps if goal.get("reverse") else 0.,
                                limits=exec_limits,
                                **hardware_motion_params(hw_site),
                            )
                            if tracking:
                                active.setdefault("tracking_provider",row["provider"])
                                v,w=target_tracking.tracked_command(v,w,stage,row["box"],exec_limits["yaw_radps"])
                            speed(v,w)
                        else:
                            speed(0.,0.)
                            current = poses.rows[-1][2]
                            if math.dist(current[:2],target[:2]) > .05:
                                stage="pivot"
                            elif abs(wrap_yaw(current[2]-target[2])) > .03:
                                stage="final"
                            elif poses.stationary(start_ns, sensor_clock_id=clock_domain):
                                request("candidate",lease=lease,measurement={"goal_ref":goal["goal_ref"],"outcome":"arrived"})
                                if deadman:
                                    deadman.armed = False
                                active=None
                    else:
                        quiet = poses.stationary(active["candidate"]["observe_after_ns"], sensor_clock_id=clock_domain)
                        if quiet:
                            witness_frame = CONTROL["odometry"]["parent_frame"] if hw_site else "world"
                            witness_ref = CONTROL["odometry"]["topic"] if hw_site else "/world/fixed_calibration/dynamic_pose/info"
                            request("verify",proof={**quiet,"start_pose":list(anchor),"goal_ref":goal["goal_ref"],
                                    "operation_id":lease["operation_id"],"boot_id":lease["boot_id"],"epoch":lease["epoch"],
                                    "frame_id":witness_frame,"axes":CONTROL["axes"],
                                    "clock_id":"host_monotonic","evidence_ref":witness_ref})
                            active=None
                except Exception as exc:
                    print(role,active["operation_id"] if active else "",type(exc).__name__,str(exc),flush=True)
                    if role=="executor":
                        speed(0.,0.)
                        if deadman:
                            deadman.trip()
                        reason = (
                            "navigation.manual_takeover" if str(exc) == "manual_takeover" else
                            "navigation.target_tracking_lost" if str(exc)=="target_tracking_lost" else
                            "navigation.motion_unconfirmed"
                        )
                        request("unknown",lease=lease,code=reason)
                    active=None
            time.sleep(.045)
    finally:
        if role=="executor":
            if deadman:
                deadman.trip()
            for _ in range(4):
                speed(0.,0.)
                time.sleep(.03)
            if active and active.get("kind")=="execute" and STOPPING.is_set():
                # Report the interrupted motion now rather than leaving the task to wait for the lease to expire.
                try:
                    request("unknown",lease=active["lease"],code="navigation.executor_stopped")
                except Exception as exc:
                    print(role,active["operation_id"],"unknown report failed",type(exc).__name__,flush=True)
        rclpy.try_shutdown()  # SIGTERM may already have shut the context down
        spinner.join(timeout=2)
        node.destroy_node()
