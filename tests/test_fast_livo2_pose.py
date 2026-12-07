"""SDD-069 AC-LIO-1/2. Odometry conversion, epoch ownership and actual ROS transport."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np

from ros_adapter.fast_livo2_pose import PoseAdapter, claim_epoch


def config():
    return {"schema_version":1, "epoch":"test-map", "boot_id":"test-lio-launch", "input_node":"/test_owner",
            "wheel_node":"/test_owner", "input_topic":"/test_lio", "wheel_topic":"/test_wheel",
            "output_topic":"/test_base", "status_topic":"/test_pose_status",
            "input_frame":"world", "input_child":"imu", "wheel_frame":"odom", "wheel_child":"foot",
            "output_frame":"explore", "output_child":"foot",
            "T_base_imu":{"translation_m":[1., 0., .3], "quaternion_xyzw":[0., 2**-.5, 0., 2**-.5],
                          "source":"known pitched mount", "source_sha256":"f"*64}}


def sample(adapter, t, role="lio", **updates):
    wheel = role == "wheel"
    sample_ns = round((t + 1.)*1e9)
    args = dict(stamp=sample_ns, wall_ns=sample_ns, now=t, frame="odom" if wheel else "world",
                child="foot" if wheel else "imu", gid=role, xyz=[0,0,0] if wheel else [3.,5.,.8],
                xyzw=[0.,0.,0.,1.] if wheel else [-.5,.5,.5,.5], linear=[0,0,0], angular=[0,0,0],
                pose_cov=[0]*36, twist_cov=[0]*36)
    return adapter.observe(role, **{**args, **updates})


def ready():
    adapter = PoseAdapter(config(), "0"*64)
    for i in range(22):
        sample(adapter, i/10, "wheel")
        sample(adapter, i/10)
    return adapter


class PoseMath(unittest.TestCase):
    def test_pitched_mount_lever_and_stationary_anchor(self):
        adapter = ready()
        np.testing.assert_allclose(adapter.status()["anchor_world_base"]["position_m"], [3.,4.,.5], atol=1e-12)
        self.assertEqual(adapter.status()["anchor_stamp_ns"], 3000000000)
        axis_cov = np.zeros((6,6))
        axis_cov[3,3] = 2.
        out = sample(adapter, 2.2, xyz=[3.,5.1,.8], linear=[0.,1.,0.], angular=[-1.,0.,0.],
                     twist_cov=axis_cov.ravel())
        np.testing.assert_allclose(out["position"], [.1,0.,0.], atol=1e-12)
        np.testing.assert_allclose(out["orientation"], [0.,0.,0.,1.], atol=1e-12)
        np.testing.assert_allclose(out["angular"], [0.,0.,1.], atol=1e-12)
        np.testing.assert_allclose(out["linear"], [0.,0.,0.], atol=1e-12)
        self.assertAlmostEqual(np.array(out["twist_cov"]).reshape(6,6)[1,1], 2.)
        # Vehicle yaw changes by 0.1 with base origin fixed. IMU swings on its lever arm.
        y = math.pi/2 + .1
        sy, cy = math.sin(y/2), math.cos(y/2)
        moved = sample(adapter, 2.3, xyz=[3.+math.cos(y),4.+math.sin(y),.8],
                       xyzw=np.array([-sy,cy,sy,cy]) / math.sqrt(2))
        np.testing.assert_allclose(moved["position"], [0,0,0], atol=1e-12)
        np.testing.assert_allclose(moved["orientation"], [0,0,math.sin(.05),math.cos(.05)], atol=1e-12)

    def test_data_faults_latch_no_reanchor(self):
        for label, t, delta in (("lio_publisher_changed",2.2,{"gid":"replacement"}),
                                ("lio_clock_reversed",2.2,{"stamp":100}),
                                ("lio_frame_changed",2.2,{"child":"other"}),
                                ("lio_pose_jump",2.2,{"xyz":[16.,5.,.8]}),
                                ("lio_stream_gap",3.2,{}), ("lio_clock_stale",2.2,{"wall_ns":4_000_000_000}),
                                ("ambiguous_lio_source",2.2,{"gid":None})):
            with self.subTest(label):
                adapter = ready()
                self.assertIsNone(sample(adapter,t,**delta))
                self.assertEqual(adapter.fault, label)
                self.assertIsNone(sample(adapter,t+.1))
        adapter = ready()
        self.assertIsNone(sample(adapter, 2.1))
        adapter.check_gap(3.)
        self.assertEqual(adapter.status()["state"],"SUSPENDED")
        adapter.check_gap(3.2)
        self.assertEqual(adapter.fault,"lio_stream_gap")

    def test_suspended_gap_requires_continuous_dual_clock_stationary_witness(self):
        for gap in (.45, .8, 1.):
            with self.subTest(gap=gap):
                adapter = ready()
                initial = adapter.status()
                first = 2.1 + gap
                for i in range(1, round(gap * 20)):
                    sample(adapter, 2.1 + i/20, "wheel")
                if gap > .45:
                    self.assertEqual(adapter.status()["state"], "SUSPENDED")
                for i in range(7):
                    t = first + i / 10
                    sample(adapter, t, "wheel")
                    result = sample(adapter, t)
                    if i < 5:
                        self.assertIsNone(result)
                        self.assertEqual(adapter.status()["state"], "SUSPENDED")
                self.assertIsNotNone(result)
                state = adapter.status()
                self.assertEqual(state["anchor_stamp_ns"], initial["anchor_stamp_ns"])
                self.assertEqual(state["anchor_world_base"], initial["anchor_world_base"])
                self.assertEqual(state["stationary_gap_recoveries"], 1)
                self.assertGreaterEqual(state["last_stationary_gap_recovery"]["witness_frames"],5)
                np.testing.assert_allclose(result["position"],[0,0,0],atol=1e-12)

    def test_recovery_rejects_motion_missing_wheels_identity_and_second_gap(self):
        for name, expected in (("wheel_gap","wheel_recovery_gap"), ("wheel_motion","wheel_recovery_moved"),
                               ("wheel_motion_pose","wheel_recovery_moved"), ("lio_offset","lio_recovery_moved"),
                               ("changed_wheel","wheel_publisher_changed"), ("second_gap","lio_recovery_interrupted")):
            with self.subTest(name=name):
                adapter = ready()
                for i in range(22, 40):
                    t = i / 10
                    if name != "wheel_gap" or i >= 30:
                        wheel = {}
                        if name=="wheel_motion" and i==26: wheel["linear"]=[.1,0,0]
                        if name=="wheel_motion_pose" and i==26: wheel["xyz"]=[.08,0,0]
                        if name=="changed_wheel" and i==26: wheel["gid"]="foreign"
                        sample(adapter,t,"wheel",**wheel)
                    if i>=29 and not (name=="second_gap" and 30<=i<36):
                        result = sample(adapter,t,**({"xyz":[3.1,5,.8]} if name=="lio_offset" else {}))
                        self.assertIsNone(result)
                self.assertEqual(adapter.fault, expected)

    def test_disputed_lio_twist_restarts_long_window_without_changing_pose_anchor(self):
        for still_after in (True, False):
            adapter=ready()
            anchor=adapter.status()["anchor_world_base"]
            outputs=[]
            for i in range(22,71):
                t=i/10
                sample(adapter,t,"wheel")
                if i<29:
                    continue
                kwargs = {}
                if i==29 or i==32 or not still_after:
                    kwargs["linear"]=[.041,0.,0.]
                out=sample(adapter,t,**kwargs)
                if out is not None:
                    outputs.append(t)
                if t<5.3:
                    self.assertIsNone(out)
            self.assertIsNone(adapter.fault)
            self.assertEqual(adapter.status()["anchor_world_base"],anchor)
            if still_after:
                self.assertGreaterEqual(outputs[0],5.3)
                receipt=adapter.last_recovery
                self.assertGreaterEqual(receipt["stationary_window_s"],2.)
                self.assertGreater(receipt["last_twist_dispute"]["linear_mps"],.025)
            else:
                self.assertFalse(outputs)
                self.assertEqual(adapter.status()["state"],"SUSPENDED")

    def test_disputed_lio_twist_never_excuses_wheel_or_pose_motion(self):
        for kind in ("wheel","lio"):
            adapter=ready()
            for i in range(22,42):
                t=i/10
                sample(adapter,t,"wheel",**({"linear":[.2,0.,0.]} if i==36 and kind=="wheel" else {}))
                if i>=29:
                    sample(adapter,t,**({"angular":[.05,0.,0.]} if i==29 else
                             {"xyz":[3.06,5.,.8]} if i==36 and kind=="lio" else {}))
            self.assertEqual(adapter.fault,kind+"_recovery_moved")
            info=adapter.status()["fault_evidence"]["measurement"]
            self.assertEqual(info["stamp_ns"],4_600_000_000)
            self.assertGreater(max(info["distance_m"],info["linear_mps"]),.035)

    def test_two_continuous_overlapping_windows(self):
        adapter = PoseAdapter(config(), "0"*64)
        for i in range(40):
            sample(adapter,i/10,"wheel",linear=[.1 if i == 13 else 0,0,0])
            result = sample(adapter,i/10)
            if i < 34:
                self.assertIsNone(result)
        self.assertEqual(adapter.status()["state"],"READY")
        adapter = PoseAdapter(config(), "0"*64)
        for i in range(40):
            if i < 12:
                sample(adapter,i/10,"wheel")
            self.assertIsNone(sample(adapter,i/10))
        self.assertIsNone(adapter.origin)

    def test_epoch_cannot_be_reanchored_after_process_or_lio_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            claim_epoch(Path(folder), config(), "a"*64)
            with self.assertRaises(FileExistsError):
                claim_epoch(Path(folder), {**config(), "boot_id":"other-launch"}, "b"*64)
            claim_epoch(Path(folder), {**config(), "epoch":"new-map"}, "b"*64)


@unittest.skipUnless(os.environ.get("EDGE_TEST_POSE_ROS") == "1", "isolated DDS domain required")
class RosLoopback(unittest.TestCase):
    def test_live_ros_transport_and_foreign_publisher(self):
        self.run_transport(False)

    def test_stationary_gap_recovery_and_permanent_long_gap(self):
        self.run_transport(True)

    def run_transport(self, recover):
        import rclpy
        from nav_msgs.msg import Odometry
        from std_msgs.msg import String
        rclpy.init()
        self.addCleanup(rclpy.shutdown)
        node = rclpy.create_node("test_owner")
        self.addCleanup(node.destroy_node)
        cfg = config()
        pubs = [node.create_publisher(Odometry, cfg[key], 10) for key in ("wheel_topic","input_topic")]
        rows, states = [], []
        node.create_subscription(Odometry,cfg["output_topic"],lambda msg: rows.append(msg),10)
        node.create_subscription(String,cfg["status_topic"],lambda msg: states.append(json.loads(msg.data)),10)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profile.json"
            path.write_text(json.dumps(cfg))
            child = subprocess.Popen([sys.executable, "-m", "ros_adapter.fast_livo2_pose", "--config",str(path),
                                      "--epoch-dir",str(Path(folder)/"epochs")])
            try:
                def tick(send_lio=True, noisy=False):
                    sent = None
                    for i, pub in enumerate(pubs):
                        if i == 1 and not send_lio:
                            continue
                        msg = Odometry()
                        msg.header.frame_id, msg.child_frame_id = (("odom","foot"),("world","imu"))[i]
                        msg.header.stamp = node.get_clock().now().to_msg()
                        msg.pose.pose.orientation.w = 1.
                        if noisy and i==1:
                            msg.twist.twist.linear.x=.041
                        pub.publish(msg)
                        if i == 1:
                            sent = msg.header.stamp.sec*10**9 + msg.header.stamp.nanosec
                    until = time.monotonic() + .045
                    while time.monotonic() < until:
                        rclpy.spin_once(node, timeout_sec=.005)
                    return sent

                end = time.monotonic() + 12
                while time.monotonic() < end and (not rows or not any(s["state"]=="READY" for s in states)):
                    self.assertIsNone(child.poll())
                    tick()
                self.assertTrue(rows, states[-1:])
                self.assertEqual((rows[-1].header.frame_id, rows[-1].child_frame_id),("explore","foot"))
                self.assertTrue(any(s["source_gids"].get("lio") and s["state"]=="READY" for s in states))
                if recover:
                    baseline = next(s for s in states if s["state"]=="READY")
                    gaps = []
                    def stamp(row):
                        return row.header.stamp.sec*10**9 + row.header.stamp.nanosec
                    for duration in (.45, .8, .65, 1.12):
                        before = tick()
                        until = time.monotonic() + duration - .045
                        while time.monotonic() < until:
                            tick(False)
                        after = tick(noisy=duration==.65)
                        states_at_return = len(states)
                        end = time.monotonic() + .43
                        while time.monotonic() < end:
                            tick()
                        self.assertFalse(any(stamp(row) > before for row in rows))
                        end = time.monotonic() + 3.
                        if duration < 1.:
                            while time.monotonic() < end and not any(s["stationary_gap_recoveries"]>len(gaps)
                                                                    for s in states[states_at_return:]):
                                tick()
                            self.assertFalse(any(s["state"]=="BLOCKED" for s in states))
                            current = states[-1]
                            accepted = next(stamp(row) for row in rows if stamp(row)>before)
                            self.assertGreaterEqual(accepted-after,2_000_000_000 if duration==.65 else 500_000_000)
                            self.assertEqual(current["anchor_stamp_ns"],baseline["anchor_stamp_ns"])
                            self.assertEqual(current["anchor_world_base"],baseline["anchor_world_base"])
                            self.assertEqual(current["epoch"],baseline["epoch"])
                            self.assertEqual(current["source_gids"],baseline["source_gids"])
                            gaps.append({"injected_s":duration,"last_stamp_ns":before,"first_input_ns":after,
                                         "first_output_ns":accepted,"receipt":current["last_stationary_gap_recovery"]})
                        else:
                            self.assertEqual(states[-1]["reason"],"lio_stream_gap")
                            self.assertFalse(any(stamp(row)>before for row in rows))
                    self.assertTrue(any(s["state"]=="SUSPENDED" for s in states))
                    destination = os.environ.get("EDGE_TEST_POSE_RECOVERY_EVIDENCE")
                    if destination:
                        source = Path(__file__).resolve().parents[1] / "ros_adapter/fast_livo2_pose.py"
                        evidence = {"scope":"isolated DDS with synthetic stationary wheel and LIO odometry",
                                    "ros_distro":os.environ["ROS_DISTRO"], "source_sha256":hashlib.sha256(source.read_bytes()).hexdigest(),
                                    "anchor_stamp_ns":baseline["anchor_stamp_ns"],"recovered":gaps,
                                    "long_gap":{"injected_s":duration,"additional_outputs":0,"state":states[-1]["state"],
                                                "reason":states[-1]["reason"]}}
                        Path(destination).write_text(json.dumps(evidence,indent=2)+"\n",encoding="utf8")
                    return
                rogue = rclpy.create_node("other_lio")
                try:
                    rogue.create_publisher(Odometry,cfg["input_topic"],10)
                    end = time.monotonic() + 6
                    while time.monotonic() < end and not any(s["state"]=="BLOCKED" for s in states):
                        tick()
                    self.assertEqual(states[-1]["state"],"BLOCKED")
                    count = len(rows)
                    for _ in range(10):
                        tick()
                    self.assertEqual(len(rows),count)
                    destination = os.environ.get("EDGE_TEST_POSE_EVIDENCE")
                    if destination:
                        source = Path(__file__).resolve().parents[1] / "ros_adapter/fast_livo2_pose.py"
                        first_ready = next(s for s in states if s["state"] == "READY")
                        evidence = {"scope":"isolated DDS with synthetic odometry", "ros_distro":os.environ["ROS_DISTRO"],
                                    "source_sha256":hashlib.sha256(source.read_bytes()).hexdigest(),
                                    "ready":first_ready, "blocked":states[-1], "output_count_before_block":count,
                                    "additional_output_after_block":len(rows) - count,
                                    "output_frames":[rows[-1].header.frame_id, rows[-1].child_frame_id]}
                        Path(destination).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
                finally:
                    rogue.destroy_node()
            finally:
                child.terminate()
                child.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
