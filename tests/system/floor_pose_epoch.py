"""Exercise the C++ external base-pose path with synthetic ROS inputs in a private DDS domain."""
import math
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import rclpy
from nav_msgs.msg import OccupancyGrid, Odometry
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import LaserScan
from std_srvs.srv import Trigger


def ns(stamp):
    return stamp.sec * 10**9 + stamp.nanosec


def run(executable, preserve=False):
    params = dict(pose_mode="external", odom_topic="/test_floor/in_pose", pose_topic="/test_floor/out_pose",
                  map_topic="/test_floor/map", scan_topic="/test_floor/scan", odom_frame="explore_odom",
                  base_frame="base_foot", laser_frame="floor_laser", map_reset_service="/test_floor/reset",
                  map_publish_hz="12.0")
    if preserve:
        params["external_preserve_frame_on_gap"]="true"
    process = subprocess.Popen([executable, "--ros-args", *(part for k,v in params.items() for part in ("-p", f"{k}:={v}"))])
    rclpy.init()
    node = rclpy.create_node("floor_pose_epoch_test")
    poses, grids = [], []
    node.create_subscription(Odometry, params["pose_topic"], poses.append, qos_profile_sensor_data)
    node.create_subscription(OccupancyGrid, params["map_topic"], grids.append, qos_profile_sensor_data)
    inputs = node.create_publisher(Odometry, params["odom_topic"], qos_profile_sensor_data)
    scans = node.create_publisher(LaserScan, params["scan_topic"], qos_profile_sensor_data)
    reset = node.create_client(Trigger, params["map_reset_service"])

    def spin(seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=.01)

    def send(*, frame="explore_odom", child="base_foot", speed=0., old=False, distance=2.):
        stamp = node.get_clock().now().to_msg()
        if old:
            stamp.sec -= 3
        msg = Odometry()
        msg.header.frame_id, msg.child_frame_id, msg.header.stamp = frame, child, stamp
        msg.pose.pose.position.x = 1.4
        msg.pose.pose.orientation.z = math.sin(.15)
        msg.pose.pose.orientation.w = math.cos(.15)
        msg.twist.twist.linear.x = speed
        inputs.publish(msg)
        scan = LaserScan()
        scan.header.frame_id, scan.header.stamp = "floor_laser", stamp
        scan.angle_min, scan.angle_max, scan.angle_increment = -.2,.2,.05
        scan.range_min, scan.range_max, scan.ranges = .1,5.,[distance]*9
        scans.publish(scan)
        spin(.045)

    try:
        assert reset.wait_for_service(timeout_sec=5), "mapper did not start"
        for _ in range(22):
            send()
        assert poses and grids and any(max(g.data) > 0 for g in grids), "expected live map/pose"
        assert all(p.header.frame_id == "explore_odom" and p.child_frame_id == "base_foot" and
                   abs(p.pose.pose.position.x-1.4) < 1e-9 and
                   abs(p.pose.pose.orientation.z-math.sin(.15)) < 1e-9 for p in poses)
        first = ns(grids[-1].info.map_load_time)
        assert first > 0
        future = reset.call_async(Trigger.Request())
        rclpy.spin_until_future_complete(node, future, timeout_sec=3)
        assert future.result().success
        epoch = int(future.result().message)
        for _ in range(8):
            send()
        assert epoch > first and ns(grids[-1].info.map_load_time) == epoch
        spin(.08)
        count = len(poses)
        for bad in (dict(frame="odom"),dict(child="lidar"),dict(speed=math.nan),dict(old=True)):
            send(**bad)
        assert len(poses) == count, "invalid external sample produced a fresh output"
        occupied = {i for i,v in enumerate(grids[-1].data) if v >= 50}
        spin(1.35 if preserve else .6)
        for _ in range(8):
            send(distance=1.1 if preserve else 2.)
        if preserve:
            new_cells = {i for i,v in enumerate(grids[-1].data) if v >= 50}
            assert ns(grids[-1].info.map_load_time)==epoch and occupied & new_cells and new_cells-occupied
            recovered_epoch=ns(grids[-1].info.map_load_time)
            node.destroy_publisher(inputs)
            inputs = node.create_publisher(Odometry,params["odom_topic"],qos_profile_sensor_data)
            spin(.4)
            for _ in range(14):
                send(distance=1.1)
            assert ns(grids[-1].info.map_load_time)>epoch, "replacement publisher reused the prior map epoch"
            destination=os.environ.get("EDGE_POSE_EPOCH_EVIDENCE")
            if destination:
                repo=Path(__file__).resolve().parents[2]
                files=["src/edge_perception_cpp/src/edge_perception_node.cpp","src/edge_perception_cpp/src/perception_core.hpp"]
                result={"scope":"isolated DDS, synthetic Odometry and LaserScan", "ros_distro":os.environ["ROS_DISTRO"],
                        "source_sha256":{f:hashlib.sha256((repo/f).read_bytes()).hexdigest() for f in files},
                        "node_binary_sha256":hashlib.sha256(Path(executable).read_bytes()).hexdigest(),
                        "initial_epoch_ns":str(first),"explicit_reset_epoch_ns":str(epoch),"same_gid_gap_s":1.35,
                        "recovered_epoch_ns":str(recovered_epoch),"retained_occupied_cells":len(occupied & new_cells),
                        "new_occupied_cells":len(new_cells-occupied),"new_gid_epoch_ns":str(ns(grids[-1].info.map_load_time))}
                Path(destination).write_text(json.dumps(result,indent=2)+"\n")
            print("fixed-frame external source preserved previous cells and epoch, new GID reset the map")
        else:
            assert ns(grids[-1].info.map_load_time) > epoch, "dropout joined two mapping epochs"
            print("external base pose, frame, twist, stale data, explicit reset and dropout epoch passed")
    finally:
        process.terminate()
        process.wait(timeout=5)
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    run(sys.argv[1],"--preserve-gap" in sys.argv[2:])
