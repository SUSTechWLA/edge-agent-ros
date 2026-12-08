"""Isolated ROS site for the SDD-090 acceptance. Run only inside its disposable container."""
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

from exploration.survey_service import Handler as SurveyHTTP
from exploration.survey_session import Survey, register_inprocess_endpoints
from exploration.survey_providers import build_provider_endpoints

ROOT = Path(__file__).resolve().parents[2]
STATE = Path("/tmp/known-map")
AGENT = "http://127.0.0.1:8090"
GRID = dict(frame="odom", resolution=.125, origin=[-4., -3., 0.], width=64, height=48, cells=[0]*3072)


def publish(endpoints, survey, revision):
    observations = []
    for view, pose in enumerate(([-.6, -.2, 0.], [0., -.25, 0.])):
        for label, category, x, y in (("消防栓", "hydrant", 1., .4), ("消防栓", "hydrant", 3., .4),
                                      ("门", "door", .9, -1.4), ("门", "door", 2.9, -1.4)):
            digest = hashlib.sha256(f"{view}/{category}/{x}".encode()).hexdigest()
            observations.append(dict(label=label, category=category, point=[x, y], pose=pose,
                source_id="sim.camera", source_kind="simulation", frame="odom", confidence=.98,
                stamp_s=20.+view, evidence_ref=digest))
    assessed = endpoints["/semantic"](dict(grid=GRID, map_id="known-map", frame="odom",
        observations=observations, multi_instance=True, pose=[0., 0.], footprint_radius=.22))
    markers = assessed["candidates"]
    assert len(markers) == 4 and all(m["state"] == "confirmed" for m in markers), markers
    ref = endpoints["/publish"](dict(map_id="known-map", operation_id="publish-"+revision,
        robot_id="sim.chassis", calibration_id="sim.camera", stamp_ns=time.time_ns(), state="completed",
        reason="known-map acceptance "+revision, grid=GRID, semantic=markers,
        scene_graph=assessed["scene_graph"]))["map_ref"]
    survey.register_hd_map({"map_ref": ref, "promote": True})
    return dict(map_ref=ref, landmarks=[{k:m[k] for k in ("entity_id","name","anchor","entrance_pose")} for m in markers])


class Plant:
    """Independent /cmd_vel consumer. Position is the integral of the applied twist."""
    def __init__(self, grid_spec=GRID, pose=(-.25, .125, 0.), field=None, brake_deceleration=.65):
        import rclpy
        from geometry_msgs.msg import Twist
        from nav_msgs.msg import Odometry, OccupancyGrid
        from rclpy.qos import qos_profile_sensor_data, QoSProfile, DurabilityPolicy
        from sensor_msgs.msg import LaserScan
        self.node = node = rclpy.create_node("known_map_chassis")
        self.x, self.y, self.yaw = pose
        self.v = self.w = 0.
        self.contacts = 0
        self.command_v = self.command_w = 0.
        self.pose_mode = "fresh"
        self.last = time.monotonic()
        self.trajectory = []
        self.events = []
        from std_msgs.msg import String
        def event(message):
            value = json.loads(message.data)
            if value.get("kind") == "action.result":
                self.events.append(value)
        node.create_subscription(String, "/edge/events", event, 100)
        def drive(msg):
            self.command_v, self.command_w = msg.linear.x, msg.angular.z
        node.create_subscription(Twist, "/cmd_vel", drive, 10)
        odom = node.create_publisher(Odometry, "/odom", qos_profile_sensor_data)
        grid = node.create_publisher(OccupancyGrid, "/map", QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        scan = node.create_publisher(LaserScan, "/scan", qos_profile_sensor_data)
        occupancy = OccupancyGrid()
        occupancy.header.frame_id = grid_spec["frame"]
        occupancy.info.map_load_time = node.get_clock().now().to_msg()
        occupancy.info.width, occupancy.info.height = grid_spec["width"], grid_spec["height"]
        occupancy.info.resolution = grid_spec["resolution"]
        occupancy.info.origin.position.x, occupancy.info.origin.position.y = grid_spec["origin"][:2]
        occupancy.info.origin.orientation.w = 1.
        occupancy.data = grid_spec["cells"]
        def sample():
            now = time.monotonic()
            dt, self.last = min(.1, now-self.last), now
            acceleration = brake_deceleration if self.command_v == 0. else .65
            self.v += max(-acceleration*dt, min(acceleration*dt, self.command_v-self.v))
            self.w += max(-2.2*dt, min(2.2*dt, self.command_w-self.w))
            x = self.x + self.v*math.cos(self.yaw)*dt
            y = self.y + self.v*math.sin(self.yaw)*dt
            if field is not None and (x, y) != (self.x, self.y) and any(
                field.is_occupied(x + dx, y + dy)
                for dx, dy in ((0., 0.), (.25, 0.), (-.25, 0.), (0., .25), (0., -.25))
            ):
                self.contacts += 1
                self.v = 0.
            else:
                self.x, self.y = x, y
            self.yaw += self.w*dt
            stamp = node.get_clock().now().to_msg()
            if not self.trajectory or now-self.trajectory[-1][0] >= .15:
                self.trajectory.append([now, self.x, self.y, self.v, self.w])
            msg = Odometry()
            msg.header.stamp, msg.header.frame_id, msg.child_frame_id = stamp, ("unrelated_frame" if self.pose_mode=="wrong" else "odom"), "base_link"
            msg.pose.pose.position.x, msg.pose.pose.position.y = self.x, self.y
            msg.pose.pose.orientation.z, msg.pose.pose.orientation.w = math.sin(self.yaw/2), math.cos(self.yaw/2)
            msg.twist.twist.linear.x, msg.twist.twist.angular.z = self.v, self.w
            if self.pose_mode != "missing":
                odom.publish(msg)
            if field is None:
                send_scan()
        def send_scan():
            stamp = node.get_clock().now().to_msg()
            rays = LaserScan()
            rays.header.stamp, rays.header.frame_id = stamp, "laser_link"
            rays.angle_min, rays.angle_max, rays.angle_increment = -1.5, 1.5, .05
            rays.range_min, rays.range_max, rays.ranges = .05, 8., [5.]*61
            if field is not None:
                rays.angle_min, rays.angle_increment = -math.pi, math.pi / 90
                rays.angle_max = rays.angle_min + 179 * rays.angle_increment
                rays.range_min, rays.range_max = .12, 9.
                rays.ranges = field.raycast_scan(self.x, self.y, self.yaw, num_rays=180,
                                                range_max=rays.range_max, lidar_offset_x=0.)
            scan.publish(rays)
        def send_grid():
            occupancy.header.stamp = node.get_clock().now().to_msg()
            grid.publish(occupancy)
        node.create_timer(.025, sample)
        if field is not None:
            node.create_timer(.10, send_scan)
        node.create_timer(.15, send_grid)


def main():
    import rclpy
    from console.server.main import Handler as ConsoleHTTP
    from observer import Observer
    from exploration.survey_ros import Rover
    assert os.environ["ROS_LOCALHOST_ONLY"] == "1" and os.environ["ROS_DOMAIN_ID"] == "174"
    STATE.mkdir()
    binary_root = Path(os.environ.get("KNOWN_MAP_INSTALL", "/opt/edge/install")) / "lib"
    native_sha256 = {name:hashlib.sha256((binary_root/name).read_bytes()).hexdigest() for name in
                     ("edge_core/edge_core_node","edge_gateway/edge_gateway_node")}
    def start(argv, env=None):
        return subprocess.Popen(argv, env=env)
    start([binary_root/"edge_core/edge_core_node", "--ros-args", "-p", f"db_path:={STATE}/core.db",
           "-p", "core_http_port:=8190", "-p", "attest_idle_ledger:=true"])
    start([binary_root/"edge_gateway/edge_gateway_node", "--ros-args", "-p", "require_scan:=true",
           "-p","enable_path_action:=true"])
    start([sys.executable, "-B", ROOT/"agent/service.py"], dict(os.environ, EDGE_TASK_DIR=str(STATE/"tasks"),
        EDGE_AGENT_BIND="127.0.0.1", EDGE_PLUGIN_DIR=str(ROOT/"capabilities/hardware-autonomy/tools"),
        EDGE_SKILL_WORKFLOWS="1", EDGE_CORE_BRIDGE_URL="http://127.0.0.1:8190"))
    rclpy.init()
    # Leave a measurable coasting interval after a zero command. Gateway observes the
    # integrated odometry and settles the operation on its own normal quiet window.
    plant = Plant(brake_deceleration=.18)
    Thread(target=rclpy.spin, args=(plant.node,), daemon=True).start()
    rover = Rover(None, "/known_map/semantics", use_sim_clock=False, pose_topic="/odom", map_topic="/map", allow_soft_epoch_reset=True)
    registry = ROOT/"capabilities/hardware-autonomy/runtime"
    endpoints = build_provider_endpoints(STATE/"maps")
    register_inprocess_endpoints("http://127.0.0.1:8138", endpoints, directory=registry)
    survey = Survey(rover, dict(radius=.22, clearance_margin_m=.05, max_step=.75, execution_mode="continuous_path",
        observed_prefix=True, max_goals=16, max_refocus=2, timeout_s=120, area={"aliases":["试验场"],"bounds":[-4.,-3.,4.,3.]},
        robot_id="sim.chassis", calibration_id="sim.camera", environment="simulation"), STATE/"survey.json", registry, AGENT)
    selected = publish(endpoints, survey, "R1")
    survey_http = ThreadingHTTPServer(("127.0.0.1", 8139), SurveyHTTP)
    survey_http.survey = survey
    Thread(target=survey_http.serve_forever, daemon=True).start()
    def tick():
        while rclpy.ok():
            rover.spin()
            survey.tick()
    Thread(target=tick, daemon=True).start()
    display = {"odom":None}
    os.environ["EDGE_SURVEY_URL"] = "http://127.0.0.1:8139"
    os.environ["EDGE_AGENT_URL"] = AGENT
    os.environ["EDGE_WEB_DIR"] = str(ROOT/"console/web")
    os.environ["EDGE_CONSOLE_DIR"] = str(STATE/"console")
    os.environ["EDGE_ENVIRONMENT"] = "simulation"
    os.environ["EDGE_ROBOT_ID"] = "sim.chassis"
    observer = Observer()
    executor = rclpy.executors.SingleThreadedExecutor()
    executor.add_node(observer)
    Thread(target=executor.spin, daemon=True).start()
    class UI(ConsoleHTTP):
        def __init__(self, *args, **kw):
            super().__init__(*args, observer=observer, **kw)
        def log_message(self, *_):
            pass
        def respond(self, status, value):
            if self.path=="/api/state" and display["odom"] is not None:
                value["sources"]["odom"] = display["odom"]
            super().respond(status,value)
        def route(self):
            parsed = urlsplit(self.path)
            path = parsed.path
            if self.command == "POST" and path.startswith("/agent/"):
                return super().do_POST()
            if self.command == "GET" and not path.startswith("/fixture/"):
                return super().do_GET()
            if path == "/fixture/control" and self.command=="POST":
                body = self.rfile.read(int(self.headers["Content-Length"]))
                change = json.loads(body)
                if "revision" in change:
                    selected.update(publish(endpoints, survey, change["revision"]))
                if "pose" in change:
                    plant.pose_mode = change["pose"]
                display.update({k:v for k,v in change.items() if k in display})
                return self.respond(200, selected)
            if path == "/fixture/facts":
                if not (STATE/"tasks/tasks.db").exists() or not (STATE/"core.db").exists():
                    return self.respond(503, {"detail":"initializing SQLite ledgers"})
                with sqlite3.connect(STATE/"core.db") as db:
                    motions = db.execute("SELECT mission_id,state FROM missions ORDER BY rowid").fetchall()
                with sqlite3.connect(STATE/"tasks/tasks.db") as db:
                    tasks = db.execute("SELECT id,state FROM tasks ORDER BY rowid").fetchall()
                    models = db.execute("SELECT task_id,kind FROM events WHERE kind IN ('model.request','llm.request')").fetchall()
                return self.respond(200, dict(**selected, motions=motions,tasks=tasks,pose=[plant.x,plant.y],
                    model_requests=models,native_sha256=native_sha256,
                    valid_pose=rover.snapshot() is not None, observation_issue=rover.observation_issue,
                    velocity=[plant.v,plant.w], receipts=plant.events,trajectory=plant.trajectory))
            return self.respond(404, {"error":"unavailable_test_surface"})
        do_GET = do_POST = route
    ThreadingHTTPServer(("0.0.0.0",8170), UI).serve_forever()


if __name__ == "__main__":
    main()
