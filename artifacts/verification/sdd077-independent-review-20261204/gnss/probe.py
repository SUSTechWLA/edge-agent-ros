"""Read-only inspection of an isolated local container. Publishes synthetic sensors, no control topics."""
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

import rclpy
from nav_msgs.msg import Odometry
from sensor_msgs.msg import NavSatFix
from std_msgs.msg import String

BIN=Path("/opt/edge/install/lib/edge_perception_cpp/slam_gnss_bridge_node")
PROC_SRC=Path("/opt/edge/src/edge_perception_cpp/src/slam_gnss_bridge_node.cpp")
CORE=Path("/opt/edge/src/edge_perception_cpp/include/edge_perception_cpp/slam_gnss_bridge_core.hpp")

def checksum(text):
    value=0
    for ch in text:
        value ^= ord(ch)
    return f"${text}*{value:02X}"

def scenario(test):
    rclpy.init()
    node=rclpy.create_node("isolated_sensor_fixture")
    statuses,health,poses=[],[],[]
    node.create_subscription(String,"/edge/localization/status",lambda v:statuses.append(json.loads(v.data)),10)
    node.create_subscription(String,"/edge/slam/base_pose/status",lambda v:health.append(json.loads(v.data)),10)
    node.create_subscription(Odometry,"/edge/slam/base_pose",poses.append,10)
    wheel=node.create_publisher(Odometry,"/lingao/odom",10)
    raw=node.create_publisher(Odometry,"/aft_mapped_to_init",10)
    nav=node.create_publisher(NavSatFix,"/review/fix",10)
    gga=node.create_publisher(String,"/rtk/gngga",10)
    folder=tempfile.TemporaryDirectory()
    store=Path(folder.name)/"review-map"
    def add_revision(name,origin):
        path=store/name
        path.mkdir(parents=True)
        (path/"occupancy.json").write_text(json.dumps(dict(width=12,height=12,resolution=.2,origin=[-1.2,-1.2,0.],
                                                           frame="map",cells=[0]*144)))
        (path/"manifest.json").write_text(json.dumps(dict(metadata=dict(map_id="review-map",enu_origin=origin))))
    opts=["--ros-args","-p","navsatfix_topic:=/review/fix"]
    if test=="revision":
        add_revision("rev-A",[31.28,121.50,5.])
        opts+=["-p",f"prior_map_path:={store}"]
    bridge=subprocess.Popen([str(BIN),*opts],stdout=subprocess.DEVNULL)
    def till(ok):
        end=time.monotonic()+10.
        while not ok():
            if time.monotonic()>end or bridge.poll() is not None:
                raise RuntimeError("fixture_timeout")
            rclpy.spin_once(node,timeout_sec=.04)
    try:
        till(lambda: statuses and min(x.get_subscription_count() for x in (wheel,raw,nav,gga))==1)
        if test=="revision":
            msg=Odometry()
            msg.header.stamp=node.get_clock().now().to_msg()
            msg.pose.pose.orientation.w=1.
            msg.header.frame_id,msg.child_frame_id="odom","base_foot"
            wheel.publish(msg)
            till(lambda:poses)
            gga.publish(String(data=json.dumps(dict(gngga=checksum("GNGGA,010101.00,3116.8000000,N,12130.0000000,E,4,22,0.70,5.000,M,0.0,M,0.8,0001"),heading_deg=90.))))
            till(lambda:statuses[-1]["aligned"] and statuses[-1]["alignment_map_ref"]["revision"]=="rev-A")
            a=statuses[-1]
            add_revision("rev-B",[32.28,121.50,5.])
            till(lambda:(statuses[-1]["alignment_map_ref"] or {}).get("revision")=="rev-B")
            b=statuses[-1]
            keys=("aligned","updates_applied","enu_origin","t_map_odom","alignment_map_ref","odom_epoch")
            assert a["updates_applied"]==b["updates_applied"] and a["t_map_odom"]==b["t_map_odom"] and b["aligned"]
            return dict(old={k:a[k] for k in keys},new={k:b[k] for k in keys},new_fix_or_scan_messages=0)
        if test=="stale":
            msg=Odometry()
            msg.header.frame_id="unexpected_world"
            msg.child_frame_id="unexpected_child"
            msg.pose.pose.orientation.w=1.
            msg.pose.pose.position.x=2.5
            wheel.publish(msg)  # default invalid 0 stamp; a single wheel sample, no LIO
            till(lambda: poses and health and statuses[-1]["map_pose"] is not None)
            p=poses[-1]
            wheel_reply=dict(input_stamp_ns=0,input_frames=[msg.header.frame_id,msg.child_frame_id],
                       output_stamp_ns=p.header.stamp.sec*10**9+p.header.stamp.nanosec,
                       output_frames=[p.header.frame_id,p.child_frame_id],output_x=p.pose.pose.position.x,
                       health=health[-1],mode=statuses[-1]["mode"],enu=statuses[-1]["enu_origin"],
                       lever=statuses[-1]["lever_arm_xy"],aligned=statuses[-1]["aligned"],map_pose=statuses[-1]["map_pose"],
                       d435_fresh_without_camera=statuses[-1]["sensors"]["d435_rgbd"]["fresh"])
            mark=statuses[-1]["stamp_ns"]
            till(lambda:statuses[-1]["stamp_ns"]-mark>3_000_000_000)
            # Current call carries an old NMEA UTC epoch and an optional heading from an unregistered publisher.
            gga.publish(String(data=json.dumps(dict(gngga=checksum("GNGGA,010101.00,3116.8000000,N,12130.0000000,E,4,22,0.70,5.000,M,0.0,M,0.8,0001"),heading_deg=90.))))
            till(lambda:statuses[-1]["aligned"] and statuses[-1]["updates_applied"]>0)
            status=statuses[-1]
            assert status["reloc_method"]=="GNSS_DUAL_HEADING_INSTANT" and health[-1]["state"]=="READY"
            answer=dict(wheel_only=wheel_reply,after_odom_lost=dict(since_single_pose_s=(status["stamp_ns"]-mark)/1e9,
                    localization={k:status[k] for k in ("aligned","map_pose","reloc_method","mode","fast_livo2_active","updates_applied")},
                    pose_status=health[-1],new_source_odom_messages=0,gnss_messages=1))
            till(lambda:statuses[-1]["stamp_ns"]-status["stamp_ns"]>1_000_000_000)
            fix=NavSatFix()
            fix.status.status=2
            fix.latitude,fix.longitude,fix.altitude=31.28,121.5,5.
            nav.publish(fix)  # Default header stamp zero and unknown covariance.
            till(lambda:statuses[-1]["rtk"]["satellites"]==14)
            answer["navsat_unknown"]=dict(input_status=2,input_covariance_type=0,input_stamp_ns=0,
                                          normalized=statuses[-1]["rtk"],updates=statuses[-1]["updates_applied"])
            assert statuses[-1]["rtk"]["admitted_tight"] and statuses[-1]["rtk"]["pos_std_m"]==.04
            return answer
        # Rotate a rigid vehicle 90 degrees about its base origin, which stays at the same point.
        # The corrected FAST-LIVO2 signal is the pose of the IMU, including its surveyed lever arm.
        offset=(.195084344375,.02329,.159122854050)
        pts=[]
        for a in (0.,math.pi/2):
            msg=Odometry()
            msg.header.frame_id="lio_candidate_world"
            msg.child_frame_id="lio_imu"
            msg.header.stamp=node.get_clock().now().to_msg()
            c,s=math.cos(a),math.sin(a)
            p=msg.pose.pose.position
            p.x,p.y,p.z=c*offset[0]-s*offset[1],s*offset[0]+c*offset[1],offset[2]
            u,v=math.sin(.6977/2),math.cos(.6977/2)
            q=msg.pose.pose.orientation
            q.x,q.y,q.z,q.w=-math.sin(a/2)*u,math.cos(a/2)*u,math.sin(a/2)*v,math.cos(a/2)*v
            n=len(poses)
            raw.publish(msg)
            till(lambda:len(poses)>n)
            pts.append([poses[-1].pose.pose.position.x,poses[-1].pose.pose.position.y])
        drift=math.dist(pts[0],pts[1])
        assert drift>.26 and drift<.29
        return dict(corrected_imu_mount_translation_m=offset,yaw_change_deg=90,true_base_center_displacement_m=0,
                    published_base_xy_m=pts,spurious_translation_m=drift)
    finally:
        bridge.send_signal(signal.SIGINT)
        bridge.wait(timeout=5)
        node.destroy_node()
        rclpy.shutdown()
        folder.cleanup()

out=dict(scope="Isolated single SDD077 component, real DDS and built candidate binary, synthetic sensors, no motion.",
         distro=os.environ.get("ROS_DISTRO"),sha256={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (BIN,PROC_SRC,CORE)})
out["actual_dds"]=scenario("stale")
out["rotation"]=scenario("rotation")
out["switch_revision"]=scenario("revision")
print(json.dumps(out,indent=2))
