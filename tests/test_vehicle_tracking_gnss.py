"""SDD-065 AC-GNSS-6. Single-origin LIO, optional independently timed GPS constraints."""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from edge_contracts.gnss_enu import SE2Transform, enu_to_lla, format_gngga, parse_navsatfix_observation, parse_rtk_gngga_json
from edge_contracts.gnss_relocalization import EpochContinuousOdomFuser, GnssSlamFusionEngine, plan_relocalization_bootstrap_vector
from perception.slam_gnss_bridge import build_localization_status_payload
from perception.tracking_gnss import VehicleTracking, gga_stamp


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "capabilities/hardware-autonomy/fast-livo2-vehicle.slam.json"

def evidence(name, value):
    folder = os.environ.get("EDGE_GNSS_ACCEPTANCE_DIR")
    if folder:
        (Path(folder) / name).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


class TrackingTests(unittest.TestCase):
    def test_bootstrap_checks_measured_sector_and_known_swept_footprint(self):
        pose = dict(odom_x=0., odom_y=0., odom_yaw=0.)
        grid = dict(origin=[-3.,-3.,0.],width=60,height=60,resolution=.1,cells=[0]*3600)
        dense=[10.]*360
        single=[None]*360
        single[180]=10.
        def plan(scan, g=grid, vehicle=None):
            return plan_relocalization_bootstrap_vector(**(vehicle or pose),scan_ranges=scan,grid_dict=g)
        self.assertIsNone(plan(None))
        self.assertIsNone(plan(single))
        self.assertIsNone(plan(dense,None))
        self.assertIsNone(plan(dense,{**grid,"cells":[-1]*3600}))
        self.assertIsNone(plan([.15]*360))
        self.assertEqual(plan(dense)["goal_odom_xy"],[1.05,0.])
        partial=dense.copy()
        partial[200:225]=[None]*25
        self.assertIsNone(plan(partial))
        side=dense.copy()
        side[270]=.36
        self.assertIsNone(plan(side))
        marked=grid["cells"].copy()
        marked[35*60+30]=-1
        self.assertIsNone(plan(dense,{**grid,"cells":marked}))
        rotated={**grid,"origin":[3.,-3.,math.pi/2]}
        self.assertEqual(plan(dense,rotated)["goal_odom_xy"],[1.05,0.])
        self.assertIsNone(plan(dense,rotated,{**pose,"odom_x":2.56}))
        self.assertIsNone(plan(dense,grid,{**pose,"odom_x":-3.02}))

    def test_rotated_warm_cache_and_repeated_inconsistent_multipath(self):
        origin = (43.123456, -77.123456, 130.)
        warm = {"origin_lla":list(origin), "map_pose":{"x":0., "y":0., "yaw":0.}}
        engine = GnssSlamFusionEngine(origin, lever_arm_xy=(-.08,0.), warm_pose=warm)
        def fix(east):
            return parse_rtk_gngga_json(format_gngga(*enu_to_lla(east,0.,origin[2],origin)))
        engine.observe_rtk(fix(.08), odom_x=0., odom_y=0., odom_yaw=0.)
        self.assertFalse(engine.aligned)
        self.assertIsNone(GnssSlamFusionEngine((43.,-77.,130.), warm_pose=warm).warm_pose)
        aligned = GnssSlamFusionEngine(origin, lever_arm_xy=(0.,0.), initial_transform=SE2Transform())
        frozen = aligned.t_map_odom.to_list()
        for east in (4.8,-4.8)*5:
            aligned.observe_rtk(fix(east), odom_x=0., odom_y=0., odom_yaw=0.)
        self.assertEqual((aligned.updates_applied, aligned.outliers_rejected), (0,10))
        self.assertEqual(frozen,aligned.t_map_odom.to_list())
        evidence("alignment-after.json",dict(stored_yaw_deg=0, physical_yaw_deg=180,
                 aligned_after_single_fix=engine.aligned, reject_count=aligned.outliers_rejected,
                 updates=aligned.updates_applied, transform=frozen))

    def test_asynchronous_wheel_bridge_preserves_covered_intervals_only(self):
        for resume_tick in (60,650):
            fuser=EpochContinuousOdomFuser()
            errors=[]
            for i in range(resume_tick+50):
                t=i/50.
                x=.2*t
                fuser.ingest_wheel_imu(x,0.,0.,mono_s=t)
                if i%5==0 and (i<=10 or i>=resume_tick):
                    fuser.ingest_livo(x,0.,0.,mono_s=t)
                errors.append(abs(fuser.pose["x"]-x))
            self.assertIsNone(fuser.continuity_fault)
            self.assertLess(max(errors),.00001)
            self.assertEqual(fuser.active_source,"fast_livo2")
        cold=EpochContinuousOdomFuser()
        cold.ingest_livo(0.,0.,0.,mono_s=0.)
        cold.ingest_livo(3.,0.,0.,mono_s=2.)
        self.assertEqual(cold.continuity_fault,"unwitnessed_lio_interval")

    def test_registration_withdrawal_preserves_local_pose_and_health_identity(self):
        tracker = VehicleTracking(MANIFEST)
        self.assertEqual(tracker.gnss_publishers,{})
        engine = GnssSlamFusionEngine(None,lever_arm_xy=None)
        now = 1796282612000000000
        health=dict(epoch="e",boot_id="b",output_topic=tracker.topic,state="READY",last_stamp_ns={"lio":now})
        tracker.health(health,"status0",0.)
        tracker.odometry(gid="pose0",frame="explore_odom",child="base_foot",stamp=now,now=now,mono=0.,x=0.,y=0.,yaw=0.)
        record=dict(calibration_revision="A",gnss_extrinsics=dict(lever_arm_m=[.12,0.,0.],parent_frame="base_foot"))
        tracker.bind_antenna(record,engine)
        tracker.bind_antenna(None,engine)
        self.assertEqual(tracker.antenna_fault,"antenna_registration_missing")
        self.assertIsNotNone(tracker.latest(now,0.))
        tracker.bind_antenna(record,engine)
        self.assertIsNone(tracker.antenna_fault)
        record["gnss_extrinsics"]["lever_arm_m"][0]=.18
        tracker.bind_antenna(record,engine)
        self.assertEqual(tracker.antenna_fault,"antenna_registration_changed")
        self.assertIsNotNone(tracker.latest(now,0.))
        tracker.health({**health, "epoch":"new"},"status0",.05)
        self.assertIsNone(tracker.latest(now,.05))
        self.assertEqual(tracker.fault,"tracking_epoch_changed")

    def test_epoch_fresh_registration_baseline_and_loss(self):
        tracker = VehicleTracking(MANIFEST)
        engine = GnssSlamFusionEngine(None,lever_arm_xy=None)
        orig = (43.123456,-77.123456,130.)
        now = 1796282612000000000
        def read(i,x):
            nonlocal now
            now += 100_000_000
            tracker.health(dict(epoch="e",boot_id="b",output_topic=tracker.topic,state="READY",
                                last_stamp_ns={"lio":now}),"health-A",i/10)
            self.assertTrue(tracker.odometry(gid="A",frame="explore_odom",child="base_foot",stamp=now,now=now,
                                             mono=i/10,x=x,y=0.,yaw=0.))
            return parse_rtk_gngga_json(format_gngga(*enu_to_lla(x,0,orig[2],orig)))
        def status():
            pose=tracker.latest(now,tracker.health_arrival)
            result=build_localization_status_payload(engine,stamp_ns=now,front_fresh=False,d435_fresh=False,
                                                     rear_fresh=False,odom_pose=pose)
            tracker.annotate(result,engine,pose,now)
            return result
        fix=read(0,0.)
        blank=status()
        self.assertIsNone(blank["map_pose"])
        self.assertIsNone(blank["gnss_origin_lla"])
        self.assertIsNone(blank["lever_arm_xy"])
        self.assertIsNone(blank["t_map_odom"])
        self.assertFalse(tracker.observation(engine,fix,kind="GGA",gid="gps",stamp=now-3_000_000_000,now=now,mono=0.))
        self.assertIsNone(engine.origin_lla)
        self.assertTrue(tracker.observation(engine,fix,kind="GGA",gid="gps",stamp=now,now=now,mono=0.))
        self.assertAlmostEqual(engine.origin_lla[0],orig[0],places=6)
        self.assertFalse(engine.aligned)
        engine.set_lever_arm(0.,0.)
        for i in range(1,14):
            x=(i-1)*.2
            fix=read(i,x)
            self.assertTrue(tracker.observation(engine,fix,kind="GGA",gid="gps",stamp=now,now=now,mono=i/10))
        self.assertTrue(engine.aligned)
        frozen = engine.t_map_odom.to_list()
        now += 3_000_000_000
        read(15,2.6)
        indoor=status()
        self.assertEqual(indoor["mode"],"INDOOR_ODOM_HOLD")
        self.assertFalse(indoor["gnss_fix_fresh"])
        self.assertFalse(indoor["rtk"]["admitted_tight"])
        self.assertEqual(indoor["t_map_odom"],frozen)
        for i in range(16,22):
            fix=read(i,2.6)
            tracker.observation(engine,fix,kind="GGA",gid="gps",stamp=now,now=now,mono=i/10)
            self.assertEqual(status()["mode"],"GNSS_REACQUIRING")
            self.assertEqual(engine.t_map_odom.to_list(),frozen)
        for i in range(22,32):
            fix=read(i,2.6+(i-22)*.2)
            tracker.observation(engine,fix,kind="GGA",gid="gps",stamp=now,now=now,mono=i/10)
        self.assertTrue(status()["gnss_constraint_live"])
        self.assertEqual(status()["odom_epoch"],"e")
        self.assertIsNone(status()["alignment_map_ref"])
        self.assertFalse(tracker.odometry(gid="B",frame="explore_odom",child="base_foot",stamp=now+1,
                                          now=now+1,mono=2.,x=2.6,y=0.,yaw=0.))
        self.assertIsNone(tracker.latest(now+1,2.))

    def test_gga_midnight_and_navsat_metadata(self):
        now=86400*10**9*20000+20_000_000
        gga=format_gngga(43.,-77.,130.,utc_hms="235959.9800")
        self.assertEqual(gga_stamp(gga,now),now-40_000_000)
        self.assertEqual(gga_stamp(json.dumps({"gngga":gga}),now),now-40_000_000)
        N=[0.]*9
        args=dict(status=2,latitude=43.,longitude=-77.,altitude=130.)
        unknown=parse_navsatfix_observation(**args,position_covariance_type=0,position_covariance=N)
        self.assertFalse(unknown.admitted_coarse)
        self.assertIsNone(unknown.satellites)
        self.assertIsNone(unknown.hdop)
        self.assertIsNone(unknown.pos_std_m)
        evidence("navsat-after.json",dict(input_status=2, covariance_type=0, admitted_tight=unknown.admitted_tight,
                 admitted_coarse=unknown.admitted_coarse, label=unknown.quality_label,
                 pos_std_m=unknown.pos_std_m, satellites=unknown.satellites, hdop=unknown.hdop))
        N[0]=N[4]=.01
        native=parse_navsatfix_observation(**args,position_covariance_type=3,position_covariance=N)
        self.assertTrue(native.admitted_coarse)
        self.assertFalse(native.admitted_tight)
        self.assertEqual(native.quality_label,"NAVSAT_DIFFERENTIAL")


@unittest.skipUnless(os.environ.get("EDGE_TEST_GNSS_ROS")=="1","private ROS domain required")
class TransportTests(unittest.TestCase):
    def test_expired_legacy_odometry_cannot_pair_with_fresh_gga(self):
        import rclpy
        from nav_msgs.msg import Odometry
        from std_msgs.msg import String
        rclpy.init()
        self.addCleanup(rclpy.shutdown)
        node=rclpy.create_node("sdd065_legacy_gap")
        self.addCleanup(node.destroy_node)
        writer=node.create_publisher(Odometry,"/audit/odom",10)
        gps=node.create_publisher(String,"/rtk/gngga",10)
        statuses=[]
        node.create_subscription(String,"/edge/localization/status",lambda m:statuses.append(json.loads(m.data)),10)
        process=subprocess.Popen([sys.executable,"-m","perception.slam_gnss_bridge","--odom-topic","/audit/odom",
                                  "--livo-odom-topic","","--livo-cloud-topic","","--slam-backend","wheel_imu_local",
                                  "--origin-lla","43.123456","-77.123456","130","--initial-t-map-odom","1","2","0","--rtk-lever-x","0"])
        self.addCleanup(process.wait,5)
        self.addCleanup(process.terminate)
        def until(predicate):
            deadline=time.monotonic()+8.
            while (not statuses or not predicate(statuses[-1])) and time.monotonic()<deadline:
                rclpy.spin_once(node,timeout_sec=.02)
                self.assertIsNone(process.poll())
            self.assertTrue(statuses and predicate(statuses[-1]),statuses[-1:])
        until(lambda d: writer.get_subscription_count()==1 and gps.get_subscription_count()==1)
        message=Odometry()
        message.header.frame_id,message.child_frame_id="odom","base_foot"
        message.header.stamp=node.get_clock().now().to_msg()
        message.pose.pose.orientation.w=1.
        writer.publish(message)
        until(lambda d: d["aligned"] and d["map_pose"] is not None)
        self.assertEqual(statuses[-1]["mode"],"PRIOR_ALIGNED")
        previous=statuses[-1]
        until(lambda d: d["mode"]=="TRACKING_UNAVAILABLE" and d["stamp_ns"]>previous["stamp_ns"]+3_200_000_000)
        before=statuses[-1]
        utc=datetime.now(timezone.utc).strftime("%H%M%S.%f")
        gps.publish(String(data=format_gngga(43.123456,-77.123456,130.,utc_hms=utc)))
        until(lambda d:d["stamp_ns"]>before["stamp_ns"]+400_000_000)
        after=statuses[-1]
        self.assertEqual(after["mode"],"TRACKING_UNAVAILABLE")
        self.assertFalse(after["aligned"])
        self.assertIsNone(after["map_pose"])
        self.assertFalse(after["rtk"]["admitted_tight"])
        self.assertEqual((after["outliers_rejected"],after["updates_applied"]),(0,0))
        fields=("mode","aligned","map_pose","outliers_rejected","updates_applied")
        evidence("dds-expired-odometry-after.json",dict(ros_distro=os.environ["ROS_DISTRO"],odom_messages=1,
                 initial={k:previous[k] for k in fields},fresh_gga_after_gap={k:after[k] for k in fields},
                 minimum_gap_s=(after["stamp_ns"]-previous["stamp_ns"])/1e9))

    def test_only_registered_base_source_and_live_gga(self):
        import rclpy
        from nav_msgs.msg import Odometry
        from sensor_msgs.msg import NavSatFix
        from std_msgs.msg import String
        rclpy.init()
        self.addCleanup(rclpy.shutdown)
        node=rclpy.create_node("fast_livo2_vehicle_pose")
        self.addCleanup(node.destroy_node)
        writer=node.create_publisher(Odometry,"/edge/slam/base_pose",10)
        health=node.create_publisher(String,"/edge/slam/base_pose/status",10)
        gps=node.create_publisher(String,"/rtk/gngga",10)
        uncommissioned=node.create_publisher(NavSatFix,"/gps/fix",10)
        statuses=[]
        node.create_subscription(String,"/edge/localization/status",lambda m: statuses.append(json.loads(m.data)),10)
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fixture=Path(folder.name)/"fixture.json"
        manifest=json.loads(MANIFEST.read_text())
        manifest["gnss_publishers"]={"/rtk/gngga":"/fast_livo2_vehicle_pose"}
        fixture.write_text(json.dumps(manifest))
        process=subprocess.Popen([sys.executable,"-m","perception.slam_gnss_bridge","--tracking-manifest",str(fixture),
                                  "--external-scan-fusion","--navsatfix-topic","/gps/fix"])
        self.addCleanup(process.wait,5)
        self.addCleanup(process.terminate)
        def feed(capture=None,fix=False,child="base_foot"):
            end=time.monotonic()+.095
            msg=Odometry()
            msg.header.stamp=node.get_clock().now().to_msg()
            msg.header.frame_id="explore_odom"
            msg.child_frame_id=child
            msg.pose.pose.orientation.w=1.
            msg.pose.pose.position.x=2.5
            writer.publish(msg)
            stamp=msg.header.stamp.sec*10**9+msg.header.stamp.nanosec
            health.publish(String(data=json.dumps(dict(output_topic="/edge/slam/base_pose",state="READY",
                                epoch="test-epoch",boot_id="boot",last_stamp_ns={"lio":stamp}))))
            if fix:
                utc=capture or datetime.now(timezone.utc).strftime("%H%M%S.%f")
                gps.publish(String(data=format_gngga(43.,-77.,130.,utc_hms=utc)))
            while time.monotonic()<end:
                rclpy.spin_once(node,timeout_sec=.01)
            self.assertIsNone(process.poll())
        def until(predicate,**kwargs):
            end=time.monotonic()+8
            while (not statuses or not predicate(statuses[-1])) and time.monotonic()<end:
                feed(**kwargs)
            self.assertTrue(statuses and predicate(statuses[-1]),statuses[-1:])
        until(lambda d:d["mode"]=="INDOOR_ODOM_HOLD" and d["tracking_pose"]["x"]==2.5)
        offline=statuses[-1]
        self.assertIsNone(statuses[-1]["map_pose"])
        self.assertIsNone(statuses[-1]["t_map_odom"])
        self.assertIsNone(statuses[-1]["gnss_origin_lla"])
        self.assertEqual(statuses[-1]["gnss_receiver"]["state"],"OFFLINE")
        unknown=NavSatFix()
        unknown.header.stamp=node.get_clock().now().to_msg()
        unknown.status.status=2
        unknown.latitude,unknown.longitude,unknown.altitude=40.,-75.,100.
        unknown.position_covariance_type=3
        unknown.position_covariance[0]=unknown.position_covariance[4]=.001
        uncommissioned.publish(unknown)
        until(lambda d:d["gnss_receiver"]["state"]=="UNCOMMISSIONED")
        self.assertIsNone(statuses[-1]["gnss_origin_lla"])
        without_source=statuses[-1]
        gps.publish(String(data=format_gngga(43.,-77.,130.,fix_quality=0,
                    utc_hms=datetime.now(timezone.utc).strftime("%H%M%S.%f"))))
        until(lambda d:d["gnss_receiver"]["state"]=="NO_FIX")
        no_fix=statuses[-1]
        self.assertIsNone(statuses[-1]["gnss_origin_lla"])
        fixed=datetime.fromtimestamp(time.time()-10,tz=timezone.utc).strftime("%H%M%S.%f")
        for _ in range(4): feed(capture=fixed,fix=True)
        self.assertIsNone(statuses[-1]["gnss_origin_lla"])
        until(lambda d:d["mode"]=="GNSS_ANTENNA_UNREGISTERED",fix=True)
        unregistered=statuses[-1]
        self.assertEqual(statuses[-1]["gnss_origin_lla"],[43.,-77.,130.])
        self.assertIsNone(statuses[-1]["map_pose"])
        until(lambda d:d["tracking_fault"]=="tracking_source_changed",child="lio_imu")
        self.assertIsNone(statuses[-1]["tracking_pose"])
        fields=("mode","aligned","tracking_pose","map_pose","t_map_odom","gnss_receiver","gnss_origin_lla","odom_epoch","tracking_fault")
        evidence("dds-site-manifest-after.json", {name:{k:d[k] for k in fields} for name,d in
                 (("offline",offline),("uncommissioned_receiver",without_source),("no_fix",no_fix),
                  ("without_antenna",unregistered),("bad_frame",statuses[-1]))})


if __name__=="__main__":
    unittest.main()
