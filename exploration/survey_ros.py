"""ROS observations and Core's bounded mission protocol for Gazebo and attended hardware."""
from collections import deque
import json
import math
import os
import time
from xml.etree.ElementTree import ParseError

import rclpy
from edge_interfaces.srv import CancelMission, GetMission, SubmitMission
from geometry_msgs.msg import Point
from nav_msgs.msg import OccupancyGrid, Odometry
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rosgraph_msgs.msg import Clock
from sensor_msgs.msg import CameraInfo, Image, LaserScan
from std_msgs.msg import String
from std_srvs.srv import Trigger

from client.mission import MissionClient
from exploration.survey_freshness import observation_issue


def ns(stamp):
    return stamp.sec * 10**9 + stamp.nanosec


def publisher_id(info):
    gid = info.get("publisher_gid") if isinstance(info, dict) else getattr(info, "publisher_gid", None)
    if gid is None:
        return None
    raw = bytes(gid)
    return raw.hex() if 0 < len(raw) <= 64 and any(raw) else None


class Rover(MissionClient):
    def __init__(
        self,
        reset_name,
        semantic_name,
        *,
        use_sim_clock=True,
        scan_frames=("laser_link",),
        base_frames=("base_link", "base_foot"),
        odom_frame="odom",
        pose_topic="/edge/perception/pose",
        map_topic="/edge/perception/map",
        allow_soft_epoch_reset=False,
    ):
        super().__init__()
        self.use_sim_clock = bool(use_sim_clock)
        self.scan_frames = tuple(scan_frames)
        self.base_frames = tuple(base_frames)
        self.odom_frame = str(odom_frame)
        self.pose_topic, self.map_topic = pose_topic, map_topic
        self.allow_soft_epoch_reset = bool(allow_soft_epoch_reset)
        self.grid = self.pose = self.scan = self.clock = None
        self.grid_source = self.pose_source = None
        self.grid_owner = self.pose_owner = None
        self.grid_epoch = self.grid_header_stamp = self.pose_header_stamp = 0
        self.localization = None
        self.tracking_topic = os.environ.get("EDGE_SURVEY_TRACKING_TOPIC","/edge/slam/base_pose")
        self.tracking_status_topic = os.environ.get("EDGE_SURVEY_TRACKING_STATUS",self.tracking_topic+"/status")
        self.tracking_poses = deque(maxlen=160)
        self.tracking_status = None
        self.create_subscription(Odometry,self.tracking_topic,self.on_tracking_pose,qos_profile_sensor_data)
        self.create_subscription(String,self.tracking_status_topic,self.on_tracking_status,10)
        self.rewind = False
        self.observation_issue = None
        self.observations = deque(maxlen=96)
        self.motion_events = deque(maxlen=64)
        self.raw_scans = deque(maxlen=20)
        self.pose_samples = deque(maxlen=120)
        self.dynamic_samples = deque(maxlen=20)
        self.action_results = {}
        self._topic_source_cache: dict[tuple[str, str | None], tuple[float, str | None, str | None]] = {}
        self._last_scan_parse_mono = 0.0
        self.view = None
        if world := os.getenv("EDGE_SURVEY_VIEW_WORLD"):
            from exploration.local_observations import LocalObservations
            try:
                self.view = LocalObservations(world)
            except (OSError, ParseError, ValueError) as error:
                self.get_logger().warning(f"Local map observations unavailable: {error}")
        if self.view and self.view.camera_topic:
            self.create_subscription(Image, self.view.camera_topic+"/depth/image_raw",
                                     lambda msg: self.view.camera("depth", msg), qos_profile_sensor_data)
            self.create_subscription(CameraInfo, self.view.camera_topic+"/camera_info",
                                     lambda msg: self.view.camera("info", msg), qos_profile_sensor_data)
        self.reset = self.create_client(Trigger, reset_name) if reset_name else None
        self.submit_path = self.create_client(SubmitMission, "/edge/submit_path")
        if self.use_sim_clock:
            self.create_subscription(Clock, "/clock", self.on_clock, qos_profile_sensor_data)
        self.create_subscription(Odometry, pose_topic, self.on_pose, qos_profile_sensor_data)
        self.create_subscription(OccupancyGrid, map_topic, self.on_grid,
                                 QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_subscription(LaserScan, "/scan", self.on_scan, qos_profile_sensor_data)
        self.create_subscription(String, semantic_name, self.on_semantic, qos_profile_sensor_data)
        self.create_subscription(String, "/edge/events", self.on_event, 100)
        self.create_subscription(String, "/edge/perception/dynamic_obstacles", self.on_dynamic, 20)
        self.create_subscription(String, "/edge/localization/status", self.on_localization, 10)
        self._spin_exec = rclpy.executors.SingleThreadedExecutor()
        self._spin_exec.add_node(self)

    def spin(self):
        self._spin_exec.spin_once(timeout_sec=.05)

    def destroy_node(self):
        if getattr(self, "_spin_exec", None) is not None:
            try:
                self._spin_exec.remove_node(self)
                self._spin_exec.shutdown(timeout_sec=0.2)
            except Exception:
                pass
            self._spin_exec = None
        return super().destroy_node()

    def topic_source(self, topic, info):
        reported = publisher_id(info)
        now_m = time.monotonic()
        cache_key = (topic, reported)
        cached = self._topic_source_cache.get(cache_key)
        if cached is not None and (now_m - cached[0]) <= 2.0:
            return cached[1], cached[2]
        endpoints = self.get_publishers_info_by_topic(topic)
        if len(endpoints) == 1:
            endpoint = endpoints[0]
            gid = bytes(endpoint.endpoint_gid)
            if any(gid) and (reported is None or gid.hex() == reported):
                res = (gid.hex(), endpoint.node_namespace.rstrip("/") + "/" + endpoint.node_name)
                self._topic_source_cache[cache_key] = (now_m, res[0], res[1])
                return res
        self._topic_source_cache[cache_key] = (now_m, None, None)
        return None, None

    def on_clock(self, message):
        now = ns(message.clock)
        if self.clock and now < self.clock[0]:
            self.rewind = True
        self.clock = now, time.monotonic()

    def on_pose(self, message, info=None):
        if self.view:
            self.view.pose(message)
        if message.child_frame_id not in self.base_frames:
            return
        p, q = message.pose.pose.position, message.pose.pose.orientation
        speed, yaw_rate = message.twist.twist.linear.x, message.twist.twist.angular.z
        yaw = math.atan2(2 * (q.w*q.z + q.x*q.y), 1 - 2 * (q.y*q.y + q.z*q.z))
        if all(map(math.isfinite, (p.x, p.y, yaw, speed, yaw_rate))):
            self.pose_source, self.pose_owner = self.topic_source(self.pose_topic, info) if hasattr(self, "pose_topic") else (None, None)
            self.pose_header_stamp = ns(message.header.stamp)
            stamp = self.pose_header_stamp or time.time_ns()
            self.pose = stamp, time.monotonic(), dict(
                x=p.x, y=p.y, yaw=yaw, frame=message.header.frame_id, child_frame=message.child_frame_id, speed=speed, yaw_rate=yaw_rate)
            self.pose_samples.append(dict(self.pose[2], stamp_ns=self.pose[0], publisher_id=self.pose_source))

    def on_grid(self, message, info=None):
        o = message.info.origin
        if abs(o.orientation.x) + abs(o.orientation.y) + abs(o.position.z) > 1e-5:
            return
        self.grid_source, self.grid_owner = self.topic_source(self.map_topic, info)
        self.grid_epoch = ns(message.info.map_load_time)
        self.grid_header_stamp = ns(message.header.stamp)
        stamp = self.grid_header_stamp or time.time_ns()
        # Keep raw signed int8 bytes from ROS OccupancyGrid without allocating 50,000+ boxed PyLongs!
        self.grid = stamp, time.monotonic(), dict(
            frame=message.header.frame_id, width=message.info.width, height=message.info.height,
            resolution=message.info.resolution,
            cells_bin=message.data.tobytes() if hasattr(message.data, "tobytes") else bytes((x & 0xFF) for x in message.data),
            origin=[o.position.x, o.position.y, 2*math.atan2(o.orientation.z, o.orientation.w)])

    def on_scan(self, message):
        if message.header.frame_id not in self.scan_frames or not message.ranges:
            return
        now_m = time.monotonic()
        stamp = ns(message.header.stamp) or time.time_ns()
        if self.scan is not None and stamp >= self.scan[0] and (now_m - self._last_scan_parse_mono) < 0.08:
            return
        self._last_scan_parse_mono = now_m
        forward = [v for i, v in enumerate(message.ranges)
                   if abs(message.angle_min+i*message.angle_increment) < .30 and
                   math.isfinite(v) and message.range_min <= v < message.range_max]
        self.scan = stamp, now_m, min(forward, default=None)
        self.raw_scans.append(dict(stamp_ns=self.scan[0], frame=message.header.frame_id,
                                   angle_min=message.angle_min, angle_max=message.angle_max,
                                   angle_increment=message.angle_increment, range_min=message.range_min,
                                   range_max=message.range_max,
                                   ranges=[message.range_max if x == math.inf else x if math.isfinite(x) else None
                                           for x in message.ranges]))

    def on_semantic(self, message):
        if len(message.data) > 8000:
            return
        try:
            result = json.loads(message.data)
        except ValueError:
            return
        if isinstance(result, dict) and isinstance(result.get("stamp_s"), (int, float)):
            self.observations.append(result)

    def on_event(self, message):
        try:
            row = json.loads(message.data)
        except ValueError:
            return
        if isinstance(row, dict) and isinstance(row.get("operation_id"), str):
            self.motion_events.append(row)
            if row.get("module")=="edge.gateway" and row.get("kind")=="action.result":
                key = row["operation_id"]
                self.action_results[key] = row
                while len(self.action_results)>120:
                    self.action_results.pop(next(iter(self.action_results)))

    def on_dynamic(self, message):
        try:
            report = json.loads(message.data)
        except ValueError:
            return
        if isinstance(report,dict) and type(report.get("stamp_ns")) is int:
            self.dynamic_samples.append(report)

    def on_tracking_pose(self, message, info=None):
        gid, owner = self.topic_source(self.tracking_topic,info)
        if not gid:
            return
        p,q = message.pose.pose.position,message.pose.pose.orientation
        yaw = math.atan2(2*(q.w*q.z+q.x*q.y),1-2*(q.y*q.y+q.z*q.z))
        self.tracking_poses.append((ns(message.header.stamp),owner,gid,message.header.frame_id,
                                    message.child_frame_id,p.x,p.y,yaw))

    def on_tracking_status(self,message,info=None):
        self.tracking_status = None
        gid,owner = self.topic_source(self.tracking_status_topic,info)
        if gid and len(message.data)<=8192:
            try:
                data = json.loads(message.data)
            except ValueError:
                return
            if isinstance(data,dict) and data.get("state")=="READY" and data.get("output_topic")==self.tracking_topic:
                self.tracking_status = (time.monotonic(),owner,gid,data)

    def observed_tracking(self, now_ns):
        report = getattr(self,"tracking_status",None)
        if not report or time.monotonic()-report[0]>1.4:
            return None
        _,status_owner,status_gid,data = report
        pose = self.pose[2]
        for stamp,owner,gid,frame,child,x,y,yaw in reversed(self.tracking_poses):
            if stamp != self.pose_header_stamp or status_owner!=owner:
                continue
            last = (data.get("last_stamp_ns") or {}).get("lio")
            if (type(last) is not int or abs(stamp-last)>1_400_000_000 or not -200_000_000<=now_ns-stamp<=1_400_000_000
                    or frame!=pose["frame"] or child!=pose.get("child_frame")
                    or not all(map(math.isfinite,(x,y,yaw))) or math.hypot(x-pose["x"],y-pose["y"])>.001
                    or abs(math.remainder(yaw-pose["yaw"],math.tau))>.001):
                return None
            return dict(odom_epoch=data.get("epoch"),odom_boot_id=data.get("boot_id"),tracking_source_gid=gid,
                        status_gid=status_gid,tracking_frame=frame,robot_base_frame=child,stamp_ns=stamp)
        return None

    def on_localization(self, message, info=None):
        gid,owner=self.topic_source("/edge/localization/status",info)
        if not gid or len(message.data) > 8192:
            self.localization = None
            return
        try:
            data = json.loads(message.data)
        except ValueError:
            return
        if isinstance(data, dict) and isinstance(data.get("t_map_odom"), list) and len(data["t_map_odom"]) == 3:
            data["localization_source_gid"] = gid
            data["localization_owner"] = owner
            self.localization = (data.get("stamp_ns", 0), time.monotonic(), data)
        else:
            self.localization = None

    def _active_clock_ns(self):
        if self.clock:
            return self.clock[0]
        if self.scan:
            return self.scan[0]
        if self.pose:
            return self.pose[0]
        return time.time_ns()

    def review_window(self):
        scans = {r["stamp_ns"]:r for r in self.raw_scans}
        poses = {r["stamp_ns"]:r for r in self.pose_samples}
        window = []
        for detection in self.dynamic_samples:
            scan,pose = scans.get(detection["stamp_ns"]),poses.get(detection.get("odom_stamp_ns"))
            if scan is not None and pose is not None:
                window.append(dict(scan=scan,pose=pose,dynamic=detection))
        return window[-12:], self._active_clock_ns()

    def latest_raw_scan(self):
        return dict(self.raw_scans[-1]) if self.raw_scans else None

    def snapshot(self):
        self.observation_issue = observation_issue(
            time.monotonic(),
            self.rewind,
            self.clock,
            self.pose,
            self.grid,
            self.scan,
            require_sim_clock=self.use_sim_clock,
            expected_frame=self.odom_frame,
        )
        if self.observation_issue:
            return None
        loc_fresh = self.localization[2] if (self.localization and time.monotonic() - self.localization[1] <= 3.0) else None
        clock_ns = self._active_clock_ns()
        return {"stamp": self.grid[0], "grid": self.grid[2], "pose": self.pose[2], "scan_m": self.scan[2],
                "map_source": self.grid_source, "pose_source": self.pose_source, "map_epoch_ns": self.grid_epoch,
                "map_owner": self.grid_owner, "pose_owner": self.pose_owner,
                "clock_domain": "ros_sim_time" if self.use_sim_clock else "ros_system_time",
                "ros_now_ns": clock_ns if self.use_sim_clock else self.get_clock().now().nanoseconds,
                "map_header_ns": self.grid_header_stamp, "pose_header_ns": self.pose_header_stamp,
                "scan_stamp_ns":self.scan[0], "pose_stamp_ns":self.pose[0],
                "localization": loc_fresh,"base_tracking":self.observed_tracking(
                    clock_ns if self.use_sim_clock else self.get_clock().now().nanoseconds),
                "local_observation": self.view.snapshot(clock_ns, self.raw_scans) if self.view else None}

    def begin(self, *, require_reset=False):
        if self.reset is not None:
            try:
                reply = self.call(self.reset, Trigger.Request(), time.monotonic()+2)
                if reply.success:
                    return int(reply.message)
                if require_reset or not self.allow_soft_epoch_reset:
                    raise ValueError("mapping_epoch_unavailable")
            except (TimeoutError, ValueError, RuntimeError):
                if require_reset or not self.allow_soft_epoch_reset:
                    raise
        elif require_reset or not self.allow_soft_epoch_reset:
            raise ValueError("mapping_epoch_unavailable")
        if self.grid is not None and self.grid[0] > 0:
            return int(self.grid[0])
        return time.time_ns()

    def dispatch(self, op, goal):
        return self.call(self.submit, SubmitMission.Request(mission_id=op, waypoints=[Point(x=goal[0], y=goal[1])]),
                         time.monotonic()+1.5)

    def status(self, op):
        return self.call(self.query, GetMission.Request(mission_id=op), time.monotonic()+1.5)

    def dispatch_path(self, op, points):
        waypoints = [Point(x=float(x), y=float(y)) for x, y in points]
        return self.call(self.submit_path, SubmitMission.Request(mission_id=op, waypoints=waypoints),
                         time.monotonic()+1.5)

    def stop(self, op):
        return self.call(self.cancel, CancelMission.Request(mission_id=op), time.monotonic()+1.5)
