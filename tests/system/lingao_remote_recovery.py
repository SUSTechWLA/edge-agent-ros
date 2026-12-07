"""Run the recovered LingAo HTTP/ROS arbiter against synthetic inputs inside a private, offline Docker container."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--legacy", action="store_true")
    args = parser.parse_args()
    if (not Path("/.dockerenv").exists() or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}
            or os.environ.get("ROS_DOMAIN_ID") != "96" or Path("/dev/lingao").exists()):
        parser.error("requires offline Docker, private IPC, ROS_DOMAIN_ID=96 and no vehicle device")
    import rclpy
    from geometry_msgs.msg import Twist
    from std_msgs.msg import String

    rclpy.init()
    node = rclpy.create_node("lingao_remote_acceptance")
    safe_rows = []
    node.create_subscription(Twist, "/cmd_vel_safe", lambda m: safe_rows.append((time.monotonic(), m)), 10)
    selected = node.create_publisher(Twist, "/mode_mux/selected_cmd_vel", 1)
    raw = node.create_publisher(Twist, "/cmd_vel", 1)
    brake = node.create_publisher(String, "/stop_cmd_vel", 10)
    spinner = threading.Thread(target=rclpy.spin, args=(node,), daemon=True)
    spinner.start()

    def web(path="/api/status", data=None):
        body = None if data is None else json.dumps(data).encode()
        req = Request("http://127.0.0.1:7070"+path, data=body, headers={"Content-Type":"application/json"})
        with urlopen(req, timeout=1.) as response:
            return json.load(response)

    def values(msg):
        return [v for axis in (msg.linear, msg.angular) for v in (axis.x, axis.y, axis.z)]

    def wait(name, check, *, budget=4., emit=None):
        end = time.monotonic() + budget
        while time.monotonic() < end:
            if emit:
                emit()
            try:
                if check():
                    return
            except URLError:
                pass
            time.sleep(.03)
        raise AssertionError(name)

    def emit(writer, vx=.0, wz=.0):
        msg = Twist()
        msg.linear.x, msg.angular.z = vx, wz
        writer.publish(msg)

    def signal(value):
        brake.publish(String(data=value))

    def velocity(vx=.0, wz=.0):
        return bool(safe_rows) and safe_rows[-1][1].linear.x == vx and safe_rows[-1][1].angular.z == wz

    def start():
        return subprocess.Popen([sys.executable, "-B", str(args.server), "--host", "127.0.0.1"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(proc):
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    proc = start()
    try:
        wait("HTTP status and ROS output", lambda: web()["ok"] is True and len(safe_rows) >= 3
             and brake.get_subscription_count() == 1)
        hmi = web()
        print("HTTP/ROS ready; startup estop:", hmi["takeover"]["estop"], flush=True)
        assert hmi["control"]["active"] is False and hmi["takeover"]["active"] is False
        if args.legacy:
            assert hmi["takeover"]["estop"] is False
            wait("legacy startup accepts raw", lambda: velocity(.031), emit=lambda:emit(raw,.031))
            signal("stop")
            wait("legacy stop", lambda:web()["takeover"]["estop"] and velocity())
            emit(raw,.041)
            time.sleep(.08)
            signal("release")
            wait("legacy replays its locked input", lambda:velocity(.041),budget=.35)
            print("Witnessed both legacy failures: initial /cmd_vel passthrough and cached velocity after release",flush=True)
            return

        assert hmi["takeover"]["estop"] is True and selected.get_subscription_count() == 1
        assert raw.get_subscription_count() == 0
        for _ in range(4):
            emit(selected,.03)
            time.sleep(.03)
        assert all(not any(values(msg)) for _,msg in safe_rows)
        try:
            web("/api/control", {"vx":.06,"seq":1})
        except HTTPError as exc:
            assert exc.code == 409
        else:
            raise AssertionError("manual command accepted while latched")
        signal("release")
        wait("disarmed native latch and recreated input", lambda:not web()["takeover"]["estop"]
             and selected.get_subscription_count() == 1)
        start_rows = len(safe_rows)
        for _ in range(6):
            emit(selected,.035)
            time.sleep(.04)
        assert len(safe_rows) > start_rows and all(not any(values(m)) for _,m in safe_rows[start_rows:])
        marker = Twist()
        marker.linear.x, marker.linear.y = -0., +0.
        marker.linear.z, marker.angular.x = -0., -0.
        marker.angular.y, marker.angular.z = +0., -0.
        signs = [math.copysign(1.,v) for v in values(marker)]
        wait("six signed zero components", lambda: safe_rows and signs ==
             [math.copysign(1.,v) for v in values(safe_rows[-1][1])], emit=lambda:selected.publish(marker))
        wait("selected passed with fresh zero", lambda:velocity(.025),emit=lambda:emit(selected,.025))
        begin = time.monotonic()
        wait("selected input timeout", velocity,budget=.95)
        print("Selected source timeout to synthetic safe zero: %.0f ms"%((time.monotonic()-begin)*1000),flush=True)

        wait("new selected", lambda:velocity(.025), emit=lambda:emit(selected,.025))
        web("/api/control",{"vx":0.,"wz":.05,"seq":2,"session":"fixture"})
        wait("manual priority",lambda:velocity(0.,.05) and web()["takeover"]["active"],emit=lambda:emit(selected,.025))
        wait("manual lease expired to zero",lambda:velocity() and not web()["control"]["active"],budget=1.1)
        wait("manual hold completes",lambda:not web()["takeover"]["active"],budget=2.)
        start_rows = len(safe_rows)
        for _ in range(4):
            emit(selected,.03)
            time.sleep(.05)
        assert all(not any(values(m)) for _,m in safe_rows[start_rows:])
        wait("new zero after takeover",lambda:signs == [math.copysign(1.,v) for v in values(safe_rows[-1][1])],
             emit=lambda:selected.publish(marker))
        wait("restored selected",lambda:velocity(.03),emit=lambda:emit(selected,.03))
        web("/api/control",{"vx":0.,"wz":.07,"seq":3,"session":"fixture"})
        wait("second active manual",lambda:velocity(0.,.07))
        signal("stop")
        wait("stop overrides manual and raw",lambda:web()["takeover"]["estop"] and velocity())
        for _ in range(3):
            emit(selected,.045)
            time.sleep(.025)
        signal("release")
        wait("native released",lambda:not web()["takeover"]["estop"])
        mark = len(safe_rows)
        time.sleep(.32)
        assert len(safe_rows) > mark and all(not any(values(m)) for _,m in safe_rows[mark:])
        stop(proc)
        mark = len(safe_rows)
        proc = start()
        wait("restart latches",lambda:web()["takeover"]["estop"] and len(safe_rows)>mark+3,
             emit=lambda:emit(selected,.05))
        assert all(not any(values(m)) for _,m in safe_rows[mark:])
        print("Passed boot/restart lock, native topic identities, six zero signs, stop/teleop priority, stale-input suppression and re-arm",flush=True)
    finally:
        stop(proc)
        node.destroy_node()
        rclpy.shutdown()
        spinner.join(2)


if __name__ == "__main__":
    main()
