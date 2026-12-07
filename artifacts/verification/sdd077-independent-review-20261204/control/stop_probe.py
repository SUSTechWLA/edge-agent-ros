"""Offline ROS regression probe. Run with Docker --network none --ipc private."""
import base64
import hashlib
import json
import os
import platform
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import time


BINARY = "/opt/edge/install/lib/edge_gateway/edge_realtime_node"
ROOT = Path("/opt/edge")


def run_case(case):
    import rclpy
    from geometry_msgs.msg import Twist
    from std_msgs.msg import String

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    flags = [BINARY, "--ros-args", "--params-file",
             str(ROOT / "capabilities/hardware-autonomy/hardware-site.yaml"),
             "-p", "enable_wheeled_adapter:=true", "-p", "db_path:=/tmp/review-" + case + ".db"]
    if case == "deployment_planner":
        flags = json.loads(base64.b64decode(os.environ["SDD077_REVIEW_COMMAND"]))
        assert flags[0] == BINARY
    if case == "lease_mode":
        flags.extend(["-p", "body_runtime:=true"])
    rclpy.init()
    node = rclpy.create_node("control_audit", enable_rosout=False)
    states = []
    commands = []
    node.create_subscription(String, "/edge/adapter/status", lambda msg: states.append(json.loads(msg.data)), 10)
    node.create_subscription(Twist, "/cmd_vel", lambda msg: commands.append((msg.linear.x, msg.angular.z)), 10)

    def until(predicate, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.025)
            if predicate():
                return True
        return False

    with tempfile.TemporaryFile(mode="w+") as logs:
        proc = subprocess.Popen(flags, stdout=logs, stderr=subprocess.STDOUT)
        try:
            until(lambda: states or proc.poll() is not None, 6)
            if case == "deployment_planner":
                logs.seek(0)
                error = [s.split("fatal error: ")[-1].strip() for s in logs if "fatal error:" in s]
                return {"exit": proc.poll(), "fatal": error}
            assert states, f"runtime exited early with {proc.poll()}"
            out = {
                "starting_latched": states[-1]["estop_latched"],
                "startup_nodes": sorted(set(node.get_node_names()) - {"control_audit"}),
                "cmd_writers": [i.node_name for i in node.get_publishers_info_by_topic("/cmd_vel")],
                "body_command_writers": [i.node_name for i in node.get_publishers_info_by_topic("/edge/body/command")],
            }
            if case == "default_legacy":
                wrong = node.create_publisher(Twist, "/stop_cmd_vel", 10)
                until(lambda: False, 0.4)
                out["twist_stop_matched_readers"] = wrong.get_subscription_count()
                msg = Twist()
                msg.linear.x = 0.30
                wrong.publish(msg)
                count = len(states)
                assert until(lambda: len(states) > count + 2, 2)
                out.update(twist_stop_events=states[-1]["estop_events"],
                           twist_latched=states[-1]["estop_latched"],
                           idle_linear_after_twist=commands[-1][0])
                node.destroy_publisher(wrong)
            stop = node.create_publisher(String, "/stop_cmd_vel", 10)
            assert until(lambda: stop.get_subscription_count() == 1, 3)
            out["string_stop_matched_readers"] = stop.get_subscription_count()
            stop.publish(String(data="stop"))
            until(lambda: proc.poll() is not None or states[-1]["estop_latched"], 3)
            out.update(exit_after_string_stop=proc.poll(), last_status_latched=states[-1]["estop_latched"])
            if proc.poll() is None and states[-1]["estop_latched"]:
                stop.publish(String(data="reset_stop"))
                out["observed_reset"] = until(lambda: not states[-1]["estop_latched"], 2)
            return out
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=5)
            node.destroy_node()
            rclpy.shutdown()


if __name__ == "__main__":
    if len(sys.argv) == 2:
        print(json.dumps(run_case(sys.argv[1])))
    else:
        data = {"environment": {"architecture": platform.machine(), "ros": os.environ.get("ROS_DISTRO"),
                                "rmw": os.environ.get("RMW_IMPLEMENTATION"),
                                "binary_sha256": hashlib.sha256(Path(BINARY).read_bytes()).hexdigest(),
                                "embedded_source_sha256": {
                                    file: hashlib.sha256((ROOT / "src/edge_gateway/src" / file).read_bytes()).hexdigest()
                                    for file in ("edge_gateway_node.cpp", "wheeled_clamp.hpp")}},
                "input": "isolated synthetic stop messages, no goal or body driver"}
        for domain, case in enumerate(("deployment_planner", "default_legacy", "lease_mode"), 171):
            result = subprocess.check_output([sys.executable, __file__, case], text=True,
                                             env={**os.environ, "ROS_DOMAIN_ID": str(domain)})
            data[case] = json.loads(result)
        print(json.dumps(data, indent=2))
