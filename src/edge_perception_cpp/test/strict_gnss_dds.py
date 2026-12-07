"""SDD-077 AC-1G. Run with a compiled launcher inside an isolated ROS domain."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from edge_contracts.calibration_registry import build_active_calibration_record
from edge_contracts.gnss_enu import enu_to_lla, format_gngga


def run(binary, manifest_file):
    import rclpy
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import NavSatFix
    from std_msgs.msg import String

    def startup(options, expected, reason):
        proc = subprocess.run([binary, *options], capture_output=True, text=True, timeout=4)
        assert proc.returncode == expected and reason in proc.stderr, (proc.returncode, proc.stderr)
        return proc.returncode

    result = {"launcher_version": subprocess.check_output([binary, "--version"], text=True).strip(),
              "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
              "no_manifest_exit": startup([], 78, "strict_tracking_manifest_required"),
              "legacy_raw_exit": startup(["--ros-args", "-p", "odom_topic:=/lingao/odom"], 64, "unsupported_gnss_launch_argument"),
              "implicit_map_rebind_exit": startup(["--prior-map-path", "/tmp/revision-B"], 64, "unsupported_gnss_launch_argument")}
    rclpy.init()
    node = rclpy.create_node("independent_fixture")
    latest = []
    node.create_subscription(String, "/edge/localization/status", lambda msg: latest.append(json.loads(msg.data)), 10)
    wheel = node.create_publisher(Odometry, "/lingao/odom", 10)
    raw = node.create_publisher(Odometry, "/aft_mapped_to_init", 10)
    gps = node.create_publisher(String, "/rtk/gngga", 10)
    nav = node.create_publisher(NavSatFix, "/review/fix", 10)
    children = []
    orig = (41., -72., 8.)
    with tempfile.TemporaryDirectory() as tempdir:
        folder = Path(tempdir)
        manifest = json.loads(manifest_file.read_text())
        manifest["gnss_publishers"] = {"/rtk/gngga": "/independent_fixture", "/review/fix": "/independent_fixture"}
        site = folder / "site.json"
        site.write_text(json.dumps(manifest))
        registry = folder / "measured-fixture.json"
        registry.write_text(json.dumps(build_active_calibration_record(calibration_revision="fixture-rev",
                            gnss_extrinsics={"parent_frame": "base_foot", "lever_arm_m": [0., 0., .37]})))
        bridge = subprocess.Popen([binary, "--tracking-manifest", site, "--navsatfix-topic", "/review/fix"],
                                  env={**os.environ, "EDGE_ACTIVE_CALIBRATION_PATH": str(registry)})
        children.append(bridge)
        def spin(seconds):
            end = time.monotonic()+seconds
            while time.monotonic() < end:
                rclpy.spin_once(node, timeout_sec=.01)
                assert all(proc.poll() is None for proc in children)
        def wait(predicate, feed=None, timeout=10):
            end = time.monotonic()+timeout
            while not latest or not predicate(latest[-1]):
                assert time.monotonic() < end, latest[-1:]
                if feed: feed()
                else: spin(.05)
            return latest[-1]
        def gga(x):
            sentence = format_gngga(*enu_to_lla(x,0.,0.,orig),
                                    utc_hms=datetime.now(timezone.utc).strftime("%H%M%S.%f"))
            gps.publish(String(data=sentence))
        arm = (.195084344375,.02329,.159122854050)
        pitch = .6977
        def sample(x=0., yaw=0., earth=False):
            w = Odometry()
            w.header.stamp = node.get_clock().now().to_msg()
            w.header.frame_id, w.child_frame_id = "odom", "base_foot"
            w.pose.pose.orientation.w = math.cos(yaw/2)
            w.pose.pose.orientation.z = math.sin(yaw/2)
            w.pose.pose.position.x = x
            wheel.publish(w)
            m = Odometry()
            m.header.stamp = w.header.stamp
            m.header.frame_id, m.child_frame_id = "lio_candidate_world", "lio_imu"
            c, s = math.cos(yaw), math.sin(yaw)
            p = m.pose.pose.position
            p.x,p.y,p.z = x+c*arm[0]-s*arm[1], s*arm[0]+c*arm[1], arm[2]
            a,b = math.sin(yaw/2),math.cos(yaw/2)
            u,v = math.sin(pitch/2),math.cos(pitch/2)
            q = m.pose.pose.orientation
            q.x,q.y,q.z,q.w = -a*u,b*u,a*v,b*v
            raw.publish(m)
            if earth: gga(x)
            spin(.065)
        try:
            no_pose = wait(lambda d: d["mode"]=="TRACKING_UNAVAILABLE")
            bad = Odometry()
            bad.header.frame_id, bad.child_frame_id = "unexpected_world","unexpected_child"
            wheel.publish(bad)
            sample(yaw=math.pi/2)
            spin(.45)
            assert wheel.get_subscription_count()==raw.get_subscription_count()==0
            assert not node.get_publishers_info_by_topic("/edge/slam/base_pose")
            assert not node.get_publishers_info_by_topic("/edge/slam/base_pose/status")
            assert not latest[-1]["sensors"]["d435_rgbd"]["fresh"] and latest[-1]["tracking_pose"] is None
            result["raw_only"] = {"wheel_subscribers": 0, "raw_lio_subscribers": 0,
                                  "base_publishers": 0, "camera_fresh": False, "mode": no_pose["mode"]}
            cfg = dict(schema_version=1,epoch="isolated-epoch",boot_id="isolated-boot",
                input_node="/independent_fixture",wheel_node="/independent_fixture",
                input_topic="/aft_mapped_to_init",wheel_topic="/lingao/odom",
                output_topic="/edge/slam/base_pose",status_topic="/edge/slam/base_pose/status",
                input_frame="lio_candidate_world",input_child="lio_imu",wheel_frame="odom",wheel_child="base_foot",
                output_frame="explore_odom",output_child="base_foot",
                T_base_imu=dict(translation_m=arm,quaternion_xyzw=[0.,math.sin(pitch/2),0.,math.cos(pitch/2)],
                                source="surveyed mount as synthetic fixture geometry",source_sha256="f"*64))
            config = folder/"pose.json"
            config.write_text(json.dumps(cfg))
            adapter = subprocess.Popen([sys.executable,"-m","ros_adapter.fast_livo2_pose","--config",
                                        config,"--epoch-dir",folder/"epoch"])
            children.append(adapter)
            start = wait(lambda d:d["mode"]=="INDOOR_ODOM_HOLD", sample)
            assert start["tracking_provider_version"]=="1.0.1" and start["odom_epoch"]==cfg["epoch"]
            assert start["tracking_frame"]=="explore_odom" and not start["aligned"]
            assert start["enu_origin"] is None and start["map_pose"] is None
            for k in range(1,17):
                sample(yaw=k*math.pi/32)
            turned = wait(lambda d: d["tracking_pose"] and abs(d["tracking_pose"]["yaw"]-math.pi/2)<.001,
                          lambda:sample(yaw=math.pi/2))
            drift = math.hypot(turned["tracking_pose"]["x"],turned["tracking_pose"]["y"])
            assert drift < 1.e-6
            result["same_base_90deg"] = dict(measured_yaw_rad=turned["tracking_pose"]["yaw"],
                       measured_translation_m=drift,epoch=turned["odom_epoch"],base_writer_count=
                       len(node.get_publishers_info_by_topic("/edge/slam/base_pose")))
            assert result["same_base_90deg"]["base_writer_count"] == 1
            def unknown_fix():
                navmsg = NavSatFix()
                navmsg.header.stamp = node.get_clock().now().to_msg()
                navmsg.status.status=2
                navmsg.latitude,navmsg.longitude,navmsg.altitude=orig
                nav.publish(navmsg)
                sample(yaw=math.pi/2)
            unknown = wait(lambda d: d["rtk"]["quality_label"]=="NAVSAT_DIFFERENTIAL", unknown_fix)
            rtk=unknown["rtk"]
            assert not rtk["admitted_tight"] and not rtk["admitted_coarse"]
            assert all(rtk[k] is None for k in ("satellites","hdop","pos_std_m"))
            result["navsat_unknown"]={k:rtk[k] for k in ("quality_label","admitted_tight","admitted_coarse","satellites","hdop","pos_std_m")}
            for k in range(18):
                sample(k*.13, math.pi/2, earth=True)
            stop_x=17*.13
            aligned=wait(lambda d:d["aligned"] and d["gnss_constraint_live"],lambda:sample(stop_x,math.pi/2,earth=True))
            assert aligned["map_pose"] and aligned["alignment_map_ref"] is None
            assert aligned["reloc_method"]=="GNSS_ACTIVE_SHORT_BASELINE"
            result["observed_baseline"]={k:aligned[k] for k in ("tracking_pose","mode","aligned","reloc_method","enu_origin","alignment_map_ref","odom_epoch","updates_applied")}
            spin(.45)
            before=latest[-1]["updates_applied"]
            for _ in range(32):
                gga(stop_x)
                spin(.10)
            stale=latest[-1]
            assert stale["mode"]=="TRACKING_UNAVAILABLE" and not stale["aligned"]
            assert stale["tracking_pose"] is None and stale["map_pose"] is None and stale["updates_applied"]==before
            result["after_tracking_stops"]={k:stale[k] for k in ("mode","aligned","tracking_pose","map_pose","updates_applied")}
            return result
        finally:
            for proc in reversed(children):
                if proc.poll() is None: proc.send_signal(signal.SIGINT)
                proc.wait(timeout=10)
            node.destroy_node()
            rclpy.shutdown()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("launcher",type=Path)
    parser.add_argument("manifest",type=Path)
    args=parser.parse_args()
    print(json.dumps(run(args.launcher,args.manifest),indent=2))
