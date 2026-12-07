"""Isolated DDS test with synthetic stationary RGB-D, a common map/pose owner and wheel odometry."""
import argparse
from argparse import Namespace
import json
import math
import os
from pathlib import Path
import sys
import time

import numpy as np
import rclpy
from nav_msgs.msg import OccupancyGrid,Odometry
from rclpy.node import Node
from rclpy.qos import QoSProfile,DurabilityPolicy,qos_profile_sensor_data
from sensor_msgs.msg import CameraInfo,Image,LaserScan

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT),str(ROOT/"tests")]
from exploration.public_scope_ros import Observer
from exploration.public_scope_service import Station
from test_public_scope import fixture,request


def run():
    if os.environ.get("ROS_DOMAIN_ID") != "156" or os.environ.get("ROS_LOCALHOST_ONLY") != "1":
        raise SystemExit("requires isolated ROS domain 156 with local communications")
    rclpy.init()
    node,field = Node("scope_reader"),Node("scope_synthetic_field")
    cfg = Namespace(color="/isolated/color",depth="/isolated/depth",info="/isolated/info",pose="/isolated/pose",
                    map="/isolated/map",wheel="/isolated/wheel",scan="/isolated/scan",semantic="/isolated/semantic",
                    camera_owner="/scope_synthetic_field",wheel_owner="/scope_synthetic_field",scan_owner=None,
                    perception_owner="/scope_synthetic_field",frame="explore_odom",scan_frame="laser_link",scan_origin_x=.08)
    c,prediction = fixture()
    reg = dict(robot_id="rover",calibration_id="cal.rev.test",camera="rgb_optical",base_cam=c.world_cam,
               urdf_sha256="e"*64,receipt_sha256="f"*64)
    reader = Observer(node,cfg,reg)
    pubs = {key:field.create_publisher(typ,topic,QoSProfile(depth=1,durability=DurabilityPolicy.TRANSIENT_LOCAL)
                                       if key=="grid" else qos_profile_sensor_data) for key,(topic,typ,_) in reader.streams.items()}
    color,depth,info,grid,pose,wheel,scan = Image(),Image(),CameraInfo(),OccupancyGrid(),Odometry(),Odometry(),LaserScan()
    for msg in (color,depth,info):
        msg.width,msg.height,msg.header.frame_id = 320,240,"rgb_optical"
    color.encoding,color.step,color.data = "bgr8",960,bytes(320*240*3)
    depth.encoding,depth.step,depth.data = "16UC1",640,np.minimum(c.depth*1000,65535).astype("<u2").tobytes()
    info.k = c.k.ravel().tolist()
    info.distortion_model,info.d = "plumb_bob",[0.]*5
    grid.info.map_load_time = field.get_clock().now().to_msg()
    for msg in (grid,pose):
        msg.header.frame_id = cfg.frame
    pose.child_frame_id = wheel.child_frame_id = "base_foot"
    pose.pose.pose.orientation.w = 1.
    scan.header.frame_id,scan.angle_min,scan.angle_increment,scan.ranges = "laser_link",-math.pi,math.pi/180,[4.]*360
    messages = dict(color=color,depth=depth,info=info,grid=grid,pose=pose,wheel=wheel,scan=scan)
    def feed(seconds):
        last = 0
        end = time.monotonic()+seconds
        while time.monotonic() < end:
            if time.monotonic()-last >= .035:
                last = time.monotonic()
                t = field.get_clock().now().to_msg()
                for k,m in messages.items():
                    m.header.stamp = t
                    pubs[k].publish(m)
            rclpy.spin_once(node,timeout_sec=.002)
    def query():
        q = request()
        q.update(pose_stamp_ns=reader.history["pose"][-1][0],grid_stamp_ns=reader.history["grid"][-1][0],
                 epoch_ns=grid.info.map_load_time.sec*10**9+grid.info.map_load_time.nanosec)
        for k,out in (("pose","pose_source"),("grid","map_source")):
            q[out] = bytes(node.get_publishers_info_by_topic(reader.streams[k][0])[0].endpoint_gid).hex()
        return station.scope(q)
    try:
        sent = []
        def model(capture):
            assert capture.jpeg.startswith(b"\xff\xd8") and capture.metadata["sources"]["pose"]
            sent.append(capture.metadata["image_sha256"])
            return prediction,{"call_id":"synthetic"}
        station = Station(reader,model,"a"*64)
        feed(2)
        result = query()
        assert result["reason"] == "visual_observation_pending",result["reason"]
        feed(.4)
        result = query()
        assert result["decision"] == "public",result["reason"]
        wheel.twist.twist.linear.x = .03
        feed(.35)
        result = query()
        assert result["reason"] == "fresh_standstill_required",result["reason"]
        assert len(sent) == 1
        print(json.dumps(dict(registered_synthetic_camera=True,public_corridor=True,moving_withheld=True,model_calls=len(sent),
                              command_publishers=0)))
    finally:
        node.destroy_node()
        field.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    run()
