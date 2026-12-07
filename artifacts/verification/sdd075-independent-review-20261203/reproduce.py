"""Reproduce the three SDD-075 review findings with synthetic public observations.

From the repository root, run in an isolated ROS 2 Humble environment with the
workspace on PYTHONPATH. For example, in PowerShell:

  docker run --rm --network none -e ROS_DOMAIN_ID=124 --mount "type=bind,source=$pwd,target=/work,readonly" -w /work --entrypoint bash ros:humble-ros-base -c 'source /opt/ros/humble/setup.bash && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:$PYTHONPATH python3 artifacts/verification/sdd075-independent-review-20261203/reproduce.py'

Use --case warm-cache, --case covariance or --case odometry to run just one.
The default prints JSON. Use --out FILE for a separate writable output.
"""
import argparse
from dataclasses import asdict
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

from edge_contracts.gnss_enu import enu_to_lla, format_gngga, parse_navsatfix_observation, parse_rtk_gngga_json
from edge_contracts.gnss_relocalization import GnssSlamFusionEngine, load_warm_pose_cache, save_warm_pose_cache


ORIGIN = (43.123456, -77.123456, 130.)
ROOT = Path(__file__).resolve().parents[3]


def rotated_warm_cache():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "warm.json"
        save_warm_pose_cache(path, map_x=0., map_y=0., map_yaw=0., origin_lla=ORIGIN, map_id="same")
        engine = GnssSlamFusionEngine(ORIGIN, lever_arm_xy=(-.08, 0.), warm_pose=load_warm_pose_cache(path))
        # Rotating the stationary base 180 degrees moves the antenna from (-.08, 0) to (+.08, 0).
        fix = parse_rtk_gngga_json(format_gngga(*enu_to_lla(.08, 0., ORIGIN[2], ORIGIN)))
        engine.observe_rtk(fix, odom_x=0., odom_y=0., odom_yaw=0.)
    pose = engine.t_map_odom.apply_pose({"x":0., "y":0., "yaw":0.})
    assert engine.aligned and engine.reloc_method == "WARM_START_GNSS_VERIFIED"
    assert math.isclose(pose["yaw"], 0., abs_tol=1.e-6)
    return {"stored_yaw_deg":0., "physical_yaw_deg":180., "true_base_xy":[0., 0.],
            "true_antenna_xy":[.08, 0.], "actual_antenna_shift_m":.16, "aligned":engine.aligned,
            "method":engine.reloc_method,"reported_map_base":pose,"reported_yaw_std_deg":engine.yaw_std_deg,
            "mode":engine.mode}


def unknown_covariance():
    # sensor_msgs/NavSatStatus.STATUS_GBAS_FIX and NavSatFix.COVARIANCE_TYPE_UNKNOWN.
    given = {"status":2, "position_covariance_type":0, "position_covariance":[0.] * 9}
    result = parse_navsatfix_observation(latitude=ORIGIN[0], longitude=ORIGIN[1], altitude=ORIGIN[2], **given)
    assert result.admitted_tight and result.quality_label == "RTK_FIXED" and result.pos_std_m == .03
    return {"input":given, "normalized":asdict(result)}


def expired_odometry():
    import rclpy
    from nav_msgs.msg import Odometry
    from std_msgs.msg import String

    # The explicitly selected domain is private when run with --network none as documented.
    if not os.environ.get("ROS_DOMAIN_ID"):
        raise ValueError("Set ROS_DOMAIN_ID in an isolated ROS environment.")
    command = [sys.executable,"-m","perception.slam_gnss_bridge","--odom-topic","/audit/odom",
               "--livo-odom-topic","","--livo-cloud-topic","","--slam-backend","wheel_imu_local",
               "--origin-lla",*(str(v) for v in ORIGIN),"--initial-t-map-odom","1","2","0","--rtk-lever-x","0"]
    rclpy.init()
    node = rclpy.create_node("sdd075_default_bridge_audit")
    child = subprocess.Popen(command, cwd=ROOT)
    statuses = []
    try:
        node.create_subscription(String,"/edge/localization/status",lambda m: statuses.append(json.loads(m.data)),10)
        odometry = node.create_publisher(Odometry,"/audit/odom",10)
        gps = node.create_publisher(String,"/rtk/gngga",10)

        def wait_for(predicate, limit=8.):
            deadline = time.monotonic() + limit
            while not predicate():
                if child.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("DDS fixture did not reach expected state")
                rclpy.spin_once(node,timeout_sec=.015)

        wait_for(lambda: odometry.get_subscription_count()==1 and gps.get_subscription_count()==1 and bool(statuses))
        assert statuses[-1]["map_pose"] is None
        assert odometry.get_subscription_count()==1
        msg = Odometry()
        msg.header.frame_id, msg.child_frame_id = "odom", "base_foot"
        msg.header.stamp = node.get_clock().now().to_msg()
        msg.pose.pose.orientation.w = 1.
        odometry.publish(msg)
        stamp = msg.header.stamp.sec * 10**9 + msg.header.stamp.nanosec
        wait_for(lambda: bool(statuses[-1]["map_pose"]) and statuses[-1]["stamp_ns"] - stamp >= 3_200_000_000)
        before = statuses[-1]
        assert before["aligned"] and before["mode"] == "PRIOR_ALIGNED" and not before["rtk"]["admitted_tight"]
        utc = datetime.now(timezone.utc).strftime("%H%M%S.%f")
        gps.publish(String(data=format_gngga(*ORIGIN, utc_hms=utc)))
        wait_for(lambda: statuses[-1]["outliers_rejected"] > before["outliers_rejected"])
        after = statuses[-1]
        # Prior (1,2) and new antenna observation (0,0) deliberately disagree. The increment
        # proves the observation reached a residual calculation with the single stale base pose.
        # The residual gate rejected this correction, leaving the published mode PRIOR_ALIGNED.
        assert after["aligned"] and after["mode"] == "PRIOR_ALIGNED"
        assert after["rtk"]["admitted_tight"] and after["map_pose"] == before["map_pose"]
        def summary(status):
            return {"age_from_status_stamp_s":(status["stamp_ns"]-stamp)/1e9, "aligned":status["aligned"],
                    "map_pose":status["map_pose"], "mode":status["mode"], "rtk_eligible":status["rtk"]["admitted_tight"],
                    "outliers_rejected":status["outliers_rejected"], "updates_applied":status["updates_applied"]}
        return {"number_of_odom_inputs":1, "odometry_stamp_ns":str(stamp), "fresh_gga_utc_hms":utc,
                "status_after_quiet":summary(before), "fresh_gga_after_odom_expired":summary(after)}
    finally:
        node.destroy_node()
        rclpy.shutdown()
        if child.poll() is None:
            child.send_signal(signal.SIGINT)
        child.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("warm-cache","covariance","odometry","all"), default="all")
    parser.add_argument("--out",type=Path)
    args = parser.parse_args()
    cases = (("warm-cache","warm_cache_rotated_in_place",rotated_warm_cache),
             ("covariance","navsatfix_unknown_covariance",unknown_covariance),
             ("odometry","expired_odometry",expired_odometry))
    files = ("edge_contracts/gnss_enu.py", "edge_contracts/gnss_relocalization.py", "perception/slam_gnss_bridge.py")
    result = {"scope":"Isolated synthetic public inputs, default SDD-075 behavior, explicit tracking manifest disabled.",
              "ros_distro":os.environ.get("ROS_DISTRO"),
              "worktree_source_sha256":{f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in files}}
    for name, key, reproduce in cases:
        if args.case in (name,"all"):
            result[key] = reproduce()
    output = json.dumps(result, indent=2) + "\n"
    if args.out:
        args.out.write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)


if __name__ == "__main__":
    main()
