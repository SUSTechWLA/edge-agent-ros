"""Unit tests for SDD-071 Digital-Twin Cockpit, live sensor codecs & uncalibrated local fusion."""
from __future__ import annotations

import base64
import math
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
CONSOLE_SRV = REPO_ROOT / "console" / "server"
if str(CONSOLE_SRV) not in sys.path:
    sys.path.insert(0, str(CONSOLE_SRV))

import cockpit_streams  # type: ignore[import-not-found]
from perception.sim_lingao_twin import pack_xyz_pointcloud2_payload, render_d435_rgbd, synthesize_mid360_sensor_points
from perception.slam_gnss_bridge import (
    fuse_asymmetric_lidars_to_scan,
    merge_scan_ranges,
    project_depth_image_to_scan,
)


class _DummyHistory:
    def page(self, *_args, **_kwargs):
        return {
            "events": [
                {
                    "seq": 1,
                    "kind": "console.started",
                    "source": "edge_console",
                    "detail": "开始采集 ROS 状态",
                    "utc": 1796012000.0,
                }
            ]
        }


class _DummyObserver:
    def __init__(self) -> None:
        self.history = _DummyHistory()
        self.cockpit = cockpit_streams.CockpitStreamHub(None)

    def snapshot(self) -> dict:
        return {
            "robot_id": "lingao-orin-nx-01",
            "environment": "simulation",
            "sources": {
                "scan": {
                    "fresh": True,
                    "age_s": 0.1,
                    "data": {
                        "range_min": 0.12,
                        "range_max": 16.0,
                        "angle_min": -math.pi,
                        "angle_increment": (2.0 * math.pi) / 360,
                        "ranges": [0.38 if abs(i - 180) <= 15 else 1.85 for i in range(360)],
                    },
                },
                "imu": {"fresh": True, "topic": "/lingao/imu/onboard_imu", "data": {"yaw": 0.25, "angular_z": 0.0}},
                "odom": {"fresh": True, "topic": "/lingao/odom", "data": {"x": 0.0, "y": 0.0, "v": 0.0, "w": 0.0}},
            },
        }


class CockpitAndLocalFusionTests(unittest.TestCase):
    def test_stale_scan_and_camera_columns_do_not_claim_side_observations(self) -> None:
        hub = cockpit_streams.CockpitStreamHub(None)
        snap = _DummyObserver().snapshot()
        snap["sources"]["scan"]["fresh"] = False
        hub._depth = {"sectors_m": {"left": 0.42, "center": 1.0, "right": 3.2}}
        hub._depth_mono = time.monotonic()
        summary = hub.summary(snap)
        self.assertTrue(all(v is None for v in summary["perimeter_m"].values()))
        self.assertEqual(summary["d435_sectors_m"]["right"], 3.2)
        hub._depth_mono -= 5
        self.assertIsNone(hub.frame_for_sensor("d435", snap)["depth"])
        self.assertIsNone(hub.summary(snap)["d435_sectors_m"])

    def test_only_fresh_individual_clouds_have_raw_sensor_provenance(self) -> None:
        hub = cockpit_streams.CockpitStreamHub(None)
        snap = _DummyObserver().snapshot()
        hub._front_lidar = {"points_3d": [[1, 0, 0.2]]}
        hub._front_lidar_mono = time.monotonic() - 5
        hub._loc_status = {"sensors": {"front_mid360": {"fresh": True}}}
        hub._loc_mono = time.monotonic()
        front = hub.frame_for_sensor("front_mid360", snap)
        rear = hub.frame_for_sensor("rear_mid360", snap)
        self.assertFalse(front["fresh"])
        self.assertIsNone(front["polar"])
        self.assertGreaterEqual(front["age_s"], 5)
        self.assertIsNone(rear["age_s"])
        self.assertEqual(rear["peer_points_3d"], [])
        self.assertIsNotNone(rear["fused_scan"])

    def test_ac8_vehicle_and_rtk_frames_expire_at_their_own_source(self) -> None:
        hub = cockpit_streams.CockpitStreamHub(None)
        snapshot = {"sources": {"odom": {"data": {"v": 0.1}, "fresh": True},
                                "imu": {"data": {"yaw": 0.3}, "fresh": True}}}
        self.assertEqual(hub.frame_for_sensor("rtk", snapshot)["alignment"], {})
        self.assertIsNone(hub.frame_for_sensor("chassis", snapshot)["battery"])
        hub._rtk = {"fix_quality": 4}
        hub._loc_status = {"mode": "RTK_FIXED"}
        hub._battery = {"voltage_v": 24.1}
        hub._loc_mono = hub._rtk_mono = hub._battery_mono = 100.0
        with patch.object(cockpit_streams.time, "monotonic", return_value=101.0):
            self.assertEqual(hub.frame_for_sensor("rtk", snapshot)["rtk"], {"fix_quality": 4})
            self.assertEqual(hub.frame_for_sensor("rtk", snapshot)["alignment"], {"mode": "RTK_FIXED"})
            self.assertEqual(hub.frame_for_sensor("chassis", snapshot)["battery"], {"voltage_v": 24.1})
            self.assertEqual(hub.frame_for_sensor("imu", snapshot)["imu"], {"yaw": 0.3})
        for source in snapshot["sources"].values():
            source["fresh"] = False
        with patch.object(cockpit_streams.time, "monotonic", return_value=112.0):
            rtk = hub.frame_for_sensor("rtk", snapshot)
            chassis = hub.frame_for_sensor("chassis", snapshot)
            self.assertEqual(rtk["age_s"], 12.0)
            self.assertFalse(rtk["fresh"])
            self.assertEqual(rtk["alignment"], {})
            self.assertIsNone(rtk["rtk"])
            self.assertIsNone(chassis["odom"])
            self.assertIsNone(chassis["battery"])
            self.assertIsNone(hub.frame_for_sensor("imu", snapshot)["imu"])

    def test_ac1_d435_depth_only_and_dual_mid360_monotonic_local_fusion(self) -> None:
        rgb, depth = render_d435_rgbd(0.0, 0.0, math.radians(15.9), width=160, height=120)
        d_scan, sectors = project_depth_image_to_scan(
            depth,
            width=160,
            height=120,
            step=320,
            encoding="16UC1",
            num_bins=360,
        )
        # Left/center obstacle should be near (~0.30 - 0.65m), right corridor significantly more open
        self.assertIsNotNone(sectors["left"])
        self.assertIsNotNone(sectors["center"])
        self.assertIsNotNone(sectors["right"])
        assert sectors["left"] is not None and sectors["right"] is not None
        self.assertLess(sectors["left"], 0.70)
        self.assertGreater(sectors["right"], 1.10)
        valid_depth_bins = [r for r in d_scan if r < 15.9]
        self.assertGreater(len(valid_depth_bins), 10)

        # Dual Mid-360 + D435 monotonic merge
        f_pts = synthesize_mid360_sensor_points(0.0, 0.0, math.radians(15.9), is_rear=False)
        r_pts = synthesize_mid360_sensor_points(0.0, 0.0, math.radians(15.9), is_rear=True)
        l_scan = fuse_asymmetric_lidars_to_scan(f_pts, r_pts, num_bins=360)
        merged = merge_scan_ranges(l_scan, d_scan, range_max=16.0)
        self.assertEqual(len(merged), 360)
        for i in range(360):
            self.assertLessEqual(merged[i], min(l_scan[i], d_scan[i]) + 1e-6)

    def test_ac2_rgb_bmp_depth_codec_and_live_records_fallback(self) -> None:
        rgb, depth = render_d435_rgbd(0.0, 0.0, 0.25, width=160, height=120)
        rgb_prev = cockpit_streams.downsample_rgb_image(rgb, width=160, height=120, step=480, encoding="rgb8")
        self.assertIsNotNone(rgb_prev)
        assert rgb_prev is not None
        raw_bmp = base64.b64decode(rgb_prev["bmp_base64"])
        self.assertTrue(raw_bmp.startswith(b"BM"))
        self.assertLess(len(raw_bmp), 48000)

        dep_prev = cockpit_streams.downsample_depth_image(depth, width=160, height=120, step=320, encoding="16UC1")
        self.assertIsNotNone(dep_prev)
        assert dep_prev is not None
        self.assertEqual(len(dep_prev["matrix_3x3_m"]), 3)
        depth_3d = cockpit_streams.backproject_depth_points_3d(dep_prev)
        self.assertGreater(len(depth_3d), 400)
        self.assertTrue(all(len(pt) == 3 and -0.05 <= pt[2] <= 2.40 for pt in depth_3d))

        obs = _DummyObserver()
        fallback = cockpit_streams.build_live_records_fallback(obs)
        self.assertTrue(fallback["live_fallback"])
        self.assertEqual(fallback["calibration_state"], "uncalibrated_nominal")
        self.assertEqual(fallback["runs"], [])
        self.assertGreaterEqual(len(fallback["events"]), 1)

        summary = obs.cockpit.summary(obs.snapshot())
        self.assertLess(summary["perimeter_m"]["front"], 0.45)
        self.assertIn("cloud_3d", summary)
        for s_id in ("d435", "front_mid360", "rear_mid360", "rtk", "imu", "chassis", "scene3d"):
            frame = obs.cockpit.frame_for_sensor(s_id, obs.snapshot())
            self.assertEqual(frame["sensor"], s_id)

        # High-resolution 3D Mid-360 point cloud: >1,500 stratified 3D points across floor (Z=0) + multi-elevation walls
        f_pts = synthesize_mid360_sensor_points(0.0, 0.0, 0.25, is_rear=False, num_az=180)
        raw_pc, n_pc = pack_xyz_pointcloud2_payload(f_pts)
        FakeField = type("FakeField", (), {})
        fields = []
        for fname, off in (("x", 0), ("y", 4), ("z", 8)):
            fld = FakeField()
            fld.name, fld.offset, fld.datatype = fname, off, 7
            fields.append(fld)
        FakeCloud = type("FakeCloud", (), {"fields": fields, "point_step": 12, "is_bigendian": False, "data": raw_pc})
        polar = cockpit_streams.summarize_pointcloud_polar(FakeCloud(), pitch_rad=0.6977, mount_xyz=(0.215, 0.0, 0.20))
        self.assertGreater(n_pc, 2200)
        self.assertGreater(polar["points_3d_count"], 1500)
        b64_bytes = base64.b64decode(polar["points_3d_b64"])
        self.assertEqual(len(b64_bytes), polar["points_3d_count"] * 6)
        self.assertLess(len(polar["points_3d_b64"]), 40000)
        pts_hi = polar["_pts_hi"]
        has_floor = any(p[2] <= 0.04 for p in pts_hi)
        has_mid_wall = any(0.35 <= p[2] <= 0.90 for p in pts_hi)
        has_high_wall = any(p[2] >= 1.10 for p in pts_hi)
        self.assertTrue(has_floor and has_mid_wall and has_high_wall, "3D cloud must span floor + mid + upper walls")

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0, "requires Linux process credential switching")
    def test_active_calibration_atomic_publication_to_distinct_reader_group(self):
        import json
        import subprocess
        import tempfile
        from calibration.board_session import Station
        from edge_contracts.calibration_registry import load_active_calibration

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.chmod(0o751)
            station = Station(json.loads((REPO_ROOT / "calibration/station/gazebo-fixed-rover.json").read_bytes()),root,root)
            target = root / "active_calibration.json"
            private = root / "sessions.json"
            private.write_text("{}")
            private.chmod(0o600)
            transform = dict(parent_frame="camera",child_frame="front_mid360",translation_m=[0.,0.,0.],
                             rotation_xyzw=[0.,0.,0.,1.])
            def publish(rev):
                return station._publish_active_calibration(calibration_revision=rev,transforms={"front":transform},
                        camera_intrinsics=None,task_id="test",method="four_hole_board",validation={})
            probe = ("import json,os,sys; from pathlib import Path; "
                     "p=Path(sys.argv[1]); print(json.dumps([os.geteuid(),os.getegid(),"
                     "json.loads(p.read_bytes())['calibration_revision'] if os.access(p,os.R_OK) else None,"
                     "os.access(p.parent/'sessions.json',os.R_OK)]))")
            def inspect(group):
                result = subprocess.run([sys.executable,"-I","-c",probe,str(target)],user=1001,group=group,
                                        extra_groups=[],check=True,capture_output=True,text=True)
                return json.loads(result.stdout)
            with patch.dict(os.environ,{"EDGE_ACTIVE_CALIBRATION_PATH":str(target),"EDGE_ACTIVE_CALIBRATION_READER_GID":""}):
                publish("rev.private")
                self.assertEqual(target.stat().st_mode & 0o777,0o600)
                self.assertEqual(inspect(1000),[1001,1000,None,False])
                with patch.dict(os.environ,{"EDGE_ACTIVE_CALIBRATION_READER_GID":"1000"}):
                    publish("rev.one")
                self.assertEqual(inspect(1000),[1001,1000,"rev.one",False])
                self.assertEqual(inspect(1002),[1001,1002,None,False])
                old_inode = target.stat().st_ino
                publish("rev.two")
                self.assertNotEqual(target.stat().st_ino,old_inode)
                self.assertEqual((target.stat().st_gid,target.stat().st_mode & 0o777),(1000,0o640))
                self.assertEqual(inspect(1000),[1001,1000,"rev.two",False])
                with patch("os.fchown",side_effect=PermissionError("group unavailable")),self.assertRaises(PermissionError):
                    publish("rev.failed")
                self.assertEqual(load_active_calibration(target)["calibration_revision"],"rev.two")
                self.assertEqual(inspect(1000),[1001,1000,"rev.two",False])
                self.assertEqual(list(root.glob(".active-cal-*.tmp")),[])

    def test_ac14_calibration_hot_reload_periodic_recalibration_and_rgb_lidar_fusion(self):
        import base64
        import os
        import struct
        import tempfile
        import time as _time
        from types import SimpleNamespace
        from edge_contracts.calibration_registry import (
            build_active_calibration_record,
            evaluate_calibration_lifecycle,
            load_active_calibration,
            write_active_calibration,
        )

        # Build a 64x48 synthetic RGB image: left half RED (220, 40, 30), right half BLUE (30, 90, 230)
        w, h = 64, 48
        rgb = bytearray(w * h * 3)
        depth = bytearray(w * h * 2)
        for y in range(h):
            for x in range(w):
                off = (y * w + x) * 3
                if x < w // 2:
                    rgb[off:off + 3] = bytes((220, 40, 30))
                else:
                    rgb[off:off + 3] = bytes((30, 90, 230))
                # Uniform foreground wall depth at 2.0 m (2000 mm)
                struct.pack_into("<H", depth, (y * w + x) * 2, 2000)

        # Camera optical frame: +Z forward, +X right, +Y down; LiDAR frame identical to camera optical for clean test
        # Two LiDAR points at z=2.0m: left (-0.3, 0, 2.0) -> red, right (+0.3, 0, 2.0) -> blue,
        # plus one occluded point behind wall at z=3.5m -> must be rejected by depth gate!
        lidar_pts = [(-0.30, 0.0, 2.00), (0.30, 0.0, 2.00), (0.0, 0.0, 3.50)]
        pc_bytes = bytearray()
        for px, py, pz in lidar_pts:
            pc_bytes.extend(struct.pack("<fff", px, py, pz))
        pc_msg = SimpleNamespace(
            fields=[
                SimpleNamespace(name="x", offset=0, datatype=7),
                SimpleNamespace(name="y", offset=4, datatype=7),
                SimpleNamespace(name="z", offset=8, datatype=7),
            ],
            point_step=12,
            is_bigendian=False,
            data=bytes(pc_bytes),
        )
        rgb_msg = SimpleNamespace(
            width=w, height=h, step=w * 3, encoding="rgb8", data=bytes(rgb),
            header=SimpleNamespace(stamp=SimpleNamespace(sec=int(_time.time()), nanosec=0)),
        )
        depth_msg = SimpleNamespace(
            width=w, height=h, step=w * 2, encoding="16uc1", data=bytes(depth),
        )

        with tempfile.TemporaryDirectory() as tmp:
            active_path = os.path.join(tmp, "active_calibration.json")
            old_env = os.environ.get("EDGE_ACTIVE_CALIBRATION_PATH")
            os.environ["EDGE_ACTIVE_CALIBRATION_PATH"] = active_path
            try:
                hub = cockpit_streams.CockpitStreamHub(None)
                hub._rgb_topic = "/camera/camera/color/image_raw"
                hub._front_lidar_topic = "/livox/lidar_192_168_123_210"
                hub._on_rgb(rgb_msg)
                hub._on_depth(depth_msg)
                hub._on_cloud("front_lidar", pc_msg, 0.6977, 0.0)

                # 1. Before calibration: uncalibrated_nominal, NO fake RGB-LiDAR true color, clear UI notice
                s0 = hub.summary({"sources": {}})
                self.assertEqual(s0["calibration_state"], "uncalibrated_nominal")
                self.assertIsNone(s0["colored_lidar_cloud"])
                self.assertFalse(s0["calibration"]["rgb_lidar_fused"])
                self.assertEqual(s0["calibration"]["reason_code"], "no_verified_calibration")
                self.assertIn("尚未完成", s0["calibration"]["notice"])

                # 2. Publish 1st calibration -> CockpitStreamHub hot-reloads without restart and fuses RGB!
                rec1 = build_active_calibration_record(
                    calibration_revision="cal.rev.1111222233334444",
                    transforms={
                        "front": {
                            "parent_frame": "camera_color_optical_frame",
                            "child_frame": "front_mid360",
                            "translation_m": [0.0, 0.0, 0.0],
                            "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                        }
                    },
                    camera_intrinsics={
                        "fx": 60.0, "fy": 60.0, "cx": 32.0, "cy": 24.0,
                        "width": w, "height": h, "source": "calibrated_joint",
                    },
                    validation={"holdout_rms_mm": 6.48},
                    published_at_unix=_time.time(),
                    recalibration_interval_days=30.0,
                )
                write_active_calibration(active_path, rec1)
                self.assertEqual(load_active_calibration(active_path)["calibration_history_count"], 1)

                hub._active_cal_check_mono = 0.0
                s1 = hub.summary({"sources": {}})
                self.assertEqual(s1["calibration_state"], "calibrated")
                self.assertTrue(s1["calibration"]["rgb_lidar_fused"])
                self.assertEqual(s1["calibration"]["revision"], "cal.rev.1111222233334444")
                self.assertEqual(s1["calibration"]["history_count"], 1)
                self.assertIsNotNone(s1["colored_lidar_cloud"])
                # Occluded 3.5m point rejected by 2.0m depth gate -> exactly 2 fused points (1 red, 1 blue)
                self.assertEqual(s1["colored_lidar_cloud"]["count"], 2)
                self.assertEqual(s1["colored_lidar_cloud"]["calibration_revision"], "cal.rev.1111222233334444")
                rgb_decoded = base64.b64decode(s1["colored_lidar_cloud"]["rgb8_b64"])
                colors = {(rgb_decoded[i], rgb_decoded[i + 1], rgb_decoded[i + 2]) for i in range(0, len(rgb_decoded), 3)}
                self.assertEqual(colors, {(220, 40, 30), (30, 90, 230)})

                # 3. Periodic recalibration (2nd calibration with shifted tx=+0.50m shifts left point into BLUE half!)
                rec2 = build_active_calibration_record(
                    calibration_revision="cal.rev.aaaabbbbccccdddd",
                    transforms={
                        "front": {
                            "parent_frame": "camera_color_optical_frame",
                            "child_frame": "front_mid360",
                            "translation_m": [0.50, 0.0, 0.0],
                            "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                        }
                    },
                    camera_intrinsics={
                        "fx": 60.0, "fy": 60.0, "cx": 32.0, "cy": 24.0,
                        "width": w, "height": h, "source": "calibrated_joint",
                    },
                    previous_record=rec1,
                    published_at_unix=_time.time(),
                    recalibration_interval_days=30.0,
                )
                self.assertEqual(rec2["calibration_history_count"], 2)
                self.assertEqual(rec2["previous_revision"], "cal.rev.1111222233334444")
                write_active_calibration(active_path, rec2)
                hub._active_cal_check_mono = 0.0
                s2 = hub.summary({"sources": {}})
                self.assertEqual(s2["calibration"]["revision"], "cal.rev.aaaabbbbccccdddd")
                self.assertEqual(s2["calibration"]["history_count"], 2)
                self.assertEqual(s2["colored_lidar_cloud"]["calibration_revision"], "cal.rev.aaaabbbbccccdddd")
                rgb_decoded2 = base64.b64decode(s2["colored_lidar_cloud"]["rgb8_b64"])
                colors2 = {(rgb_decoded2[i], rgb_decoded2[i + 1], rgb_decoded2[i + 2]) for i in range(0, len(rgb_decoded2), 3)}
                # With +0.50m X shift, x=-0.30 -> +0.20 (right/blue half!) and x=+0.30 -> +0.80 (blue half!)
                self.assertEqual(colors2, {(30, 90, 230)})

                # 4. Periodic mechanical-wear expiration (>30 days) flags recalibration_recommended while keeping fusion alive
                aged = evaluate_calibration_lifecycle(
                    rec2,
                    now_unix=rec2["published_at_unix"] + 35.0 * 86400.0,
                    recalibration_interval_days=30.0,
                    has_live_colored_cloud=True,
                )
                self.assertEqual(aged["state"], "recalibration_recommended")
                self.assertTrue(aged["recalibration_due"])
                self.assertTrue(aged["rgb_lidar_fused"])
                self.assertEqual(aged["reason_code"], "mechanical_wear_interval_exceeded")
                self.assertIn("机械损耗", aged["notice"])
            finally:
                if old_env is None:
                    os.environ.pop("EDGE_ACTIVE_CALIBRATION_PATH", None)
                else:
                    os.environ["EDGE_ACTIVE_CALIBRATION_PATH"] = old_env

    def test_ac15_mid360_tag_noise_filtering_and_fastlivo2_pointcloud_quality(self):
        from edge_contracts.mid360_filter import (
            is_clean_livox_tag,
            pack_livox_pointcloud2_records,
            unpack_livox_pointcloud2_records,
        )
        from perception.mid360_cloud_processor import process_livox_pointcloud2_bytes

        self.assertTrue(is_clean_livox_tag(0))
        self.assertTrue(is_clean_livox_tag(64))
        for noisy_tag in (1, 2, 4, 8, 16, 32, 65):
            self.assertFalse(is_clean_livox_tag(noisy_tag))

        # Construct realistic official livox_ros_driver2 PointXYZRTLT frame (wall cluster + noisy tags + blind zone + isolated flying speck)
        records = []
        # 40 clean wall points at x=2.0m with monotonic per-point timestamps & lines
        for idx in range(40):
            y = -0.40 + (idx % 10) * 0.05
            z = 0.20 + (idx // 10) * 0.05
            records.append((2.0, y, z, 85.0, 0, idx % 4, 1000.0 + idx * 0.0001))
        # 5 spatial/ambient noise-tagged points (tag=16, 32, 2, 4, 1)
        for bad_tag in (16, 32, 2, 4, 1):
            records.append((2.0, 0.0, 0.3, 12.0, bad_tag, 0, 1005.0))
        # 1 blind-zone reflection (< 0.18m)
        records.append((0.05, 0.02, 0.01, 200.0, 0, 0, 1006.0))
        # 1 isolated floating multipath outlier far from any surface
        records.append((9.5, -6.2, 3.8, 5.0, 0, 1, 1007.0))

        raw_bytes = pack_livox_pointcloud2_records(records)
        fields = [
            ("x", 0, 7), ("y", 4, 7), ("z", 8, 7), ("intensity", 12, 7),
            ("tag", 16, 2), ("line", 17, 2), ("timestamp", 18, 8),
        ]
        packed, count, stats = process_livox_pointcloud2_bytes(
            raw_bytes, point_step=26, fields=fields, is_bigendian=False,
        )
        self.assertEqual(stats["raw"], 47)
        self.assertEqual(stats["tag_rejected"], 5)
        self.assertEqual(stats["range_rejected"], 1)
        self.assertEqual(stats["outlier_rejected"], 1)
        self.assertEqual(count, 40)
        unpacked = unpack_livox_pointcloud2_records(packed, point_step=26, fields=fields)
        self.assertEqual(len(unpacked), 40)
        # Verify per-point monotonic timestamps and line IDs are preserved bit-accurately for FAST-LIVO2
        stamps = [r[6] for r in unpacked]
        self.assertEqual(stamps, sorted(stamps))
        self.assertAlmostEqual(stamps[0], 1000.0, places=6)
        self.assertAlmostEqual(stamps[-1], 1000.0 + 39 * 0.0001, places=6)

    def test_ac15_cpp_perception_engine_telemetry_and_cockpit_summary(self):
        hub = cockpit_streams.CockpitStreamHub(None)
        snap = _DummyObserver().snapshot()
        snap["sources"]["map"] = {"fresh": True, "rate_hz": 10.0, "data": {}}
        snap["sources"]["scan"]["rate_hz"] = 10.0
        snap["sources"]["perception"] = {
            "fresh": True,
            "data": {
                "engine": "cpp_O3",
                "map_proc_us": 175.4,
                "scan_proc_us": 82.1,
                "active_scan_sources": ["front_mid360", "rear_mid360", "d435_depth"],
            },
        }
        hub._lidar_quality = {
            "engine": "cpp_O3",
            "fast_livo2_ready": True,
            "streams": {"front": {"proc_ms": 0.34, "clean": 8800, "fresh": True}},
        }
        hub._lidar_quality_mono = time.monotonic()
        summary = hub.summary(snap)
        slam_map = summary["slam_map"]
        self.assertEqual(slam_map["engine"], "cpp_O3")
        self.assertTrue(slam_map["fast_livo2_ready"])
        self.assertAlmostEqual(slam_map["lidar_proc_ms"], 0.34, places=2)
        self.assertAlmostEqual(slam_map["map_proc_us"], 175.4, places=1)
        self.assertAlmostEqual(slam_map["map_hz"], 10.0, places=1)
        self.assertEqual(summary["active_scan_sources"], ["front_mid360", "rear_mid360", "d435_depth"])

    def test_ac15_stationary_voxel_stabilization_suppresses_shimmer_and_clears_on_motion(self):
        hub = cockpit_streams.CockpitStreamHub(None)
        voxels: dict = {}
        # Accumulate 6 stationary frames of a real desk wall at x=2.0m (with +-1.5cm ToF jitter)
        # plus a 1-frame far floating speck at x=3.5m, z=2.0m and a high ceiling point at z=2.05m
        for step in range(6):
            jitter = (0.015 if step % 2 == 0 else -0.015)
            pts = [[2.0 + jitter, -0.3 + i * 0.05, 0.75] for i in range(10)]
            if step == 2:
                pts.append([3.5, 1.2, 1.4])  # 1-frame transient multipath speck
            pts.append([2.2, 0.0, 2.02])  # high ceiling point
            hub._merge_stationary_voxels(voxels, pts, now=100.0 + step * 0.2)

        sel1 = hub._select_stable_voxels(voxels, frames=6, limit=10)
        sel2 = hub._select_stable_voxels(voxels, frames=6, limit=10)
        # Deterministic ordering -> zero frame-to-frame shimmer!
        self.assertEqual(sel1, sel2)
        self.assertEqual(len(sel1), 10)
        # Single-frame transient speck suppressed & high ceiling deprioritized behind workspace desk points
        self.assertTrue(all(abs(p[0] - 2.0) < 0.02 and p[2] < 1.0 for p in sel1))

        # Verify motion immediately clears stationary voxel accumulator (zero ghost trails)
        hub._front_static_voxels = dict(voxels)
        hub._front_static_frames = 6
        snap = _DummyObserver().snapshot()
        snap["sources"]["odom"]["data"]["v"] = 0.18
        hub.summary(snap)
        self.assertEqual(hub._front_static_voxels, {})
        self.assertEqual(hub._front_static_frames, 0)

    def test_ac16_d435_flying_pixel_rejection_disparity_ema_and_zero_scramble(self):
        import struct

        # 1. Flying pixel rejection at depth discontinuity (1000mm foreground | 420mm flying seam | 2200mm wall)
        w, h = 160, 120
        buf = bytearray(w * h * 2)
        for y in range(20, 100):
            for x in range(16, 78):
                struct.pack_into("<H", buf, (y * w + x) * 2, 1000)
            struct.pack_into("<H", buf, (y * w + 78) * 2, 420)  # edge flying pixel
            for x in range(79, 144):
                struct.pack_into("<H", buf, (y * w + x) * 2, 2200)
        # Also place noisy far wall at 4200mm in top rows
        for y in range(2, 18):
            for x in range(16, 144):
                struct.pack_into("<H", buf, (y * w + x) * 2, 4200)

        prev = cockpit_streams.downsample_depth_image(buf, width=w, height=h, step=w * 2, encoding="16UC1")
        self.assertIsNotNone(prev)
        assert prev is not None
        nonzero = [mm for mm in prev["cells_mm"] if mm > 0]
        self.assertTrue(nonzero)
        # Every 420 mm flying seam pixel must be eliminated
        self.assertTrue(all(mm >= 950 for mm in nonzero), f"flying pixel leaked: min={min(nonzero)}")

        # 2. Backprojection clamps > 2800mm noisy far stereo depth AND is deterministic (zero scramble on +1 pixel)
        pts_a = cockpit_streams.backproject_depth_points_3d(prev, max_points=650)
        self.assertTrue(pts_a)
        self.assertTrue(all(p[0] <= 0.225 + 2.82 for p in pts_a), "far >2.8m depth must not enter 3D cloud")
        prev_plus1 = {**prev, "cells_mm": list(prev["cells_mm"])}
        prev_plus1["cells_mm"][10 * 80 + 40] = 1150
        pts_b = cockpit_streams.backproject_depth_points_3d(prev_plus1, max_points=650)
        set_a = {(round(p[0], 2), round(p[1], 2), round(p[2], 2)) for p in pts_a}
        set_b = {(round(p[0], 2), round(p[1], 2), round(p[2], 2)) for p in pts_b}
        iou = len(set_a & set_b) / max(1, len(set_a | set_b))
        self.assertGreater(iou, 0.95, f"deterministic voxel hash should prevent scramble (IoU={iou:.3f})")

        # 3. Disparity EMA damps +/-20mm shimmer, bridges 1-frame dropout, and resets instantly on real jump
        hub = cockpit_streams.CockpitStreamHub(None)
        hub._stationary_state = True
        seq_center = []
        for idx in range(8):
            jitter = 20 if idx % 2 == 0 else -20
            cells = [0 if (idx == 6 and k == 0) else (1500 + jitter) for k in range(16)]
            out = hub._stabilize_depth_grid({"grid_w": 4, "grid_h": 4, "cells_mm": cells})
            seq_center.append(out["cells_mm"][0])
        # Dropout at frame 6 is bridged without flickering to 0, and smoothed range stays tight around 1500mm
        self.assertGreater(seq_center[6], 1450)
        self.assertLess(max(seq_center[4:]) - min(seq_center[4:]), 16)
        # Sudden real obstacle at 700mm (jump > 90mm) resets immediately (zero ghosting)
        out_jump = hub._stabilize_depth_grid({"grid_w": 4, "grid_h": 4, "cells_mm": [700] * 16})
        self.assertEqual(out_jump["cells_mm"][0], 0)  # requires 2nd consistent frame after warmup
        out_jump2 = hub._stabilize_depth_grid({"grid_w": 4, "grid_h": 4, "cells_mm": [700] * 16})
        self.assertLess(abs(out_jump2["cells_mm"][0] - 700), 5)

        # 4. Near-field (< 1.2m) 1-frame stray Mid-360 speck is suppressed after warmup
        voxels: dict = {}
        for f in range(6):
            pts = [[0.80, 0.0, 0.30]]
            if f == 3:
                pts.append([0.38, 0.02, 0.25])  # single-frame near ghost speck
            hub._merge_stationary_voxels(voxels, pts, now=200.0 + f * 0.2)
        sel = hub._select_stable_voxels(voxels, frames=6, limit=10)
        self.assertEqual(len(sel), 1)
        self.assertAlmostEqual(sel[0][0], 0.80, places=2)

        # 5. Forward target-corridor (0.40<=bx<=4.0, |by|<=1.05, 0.04<=bz<=1.45) is preserved 100% over distant room clutter
        board_pts = [(2.50, -0.50 + 0.06 * ix, 0.15 + 0.06 * iz) for ix in range(18) for iz in range(15)]
        clutter_pts = [(-3.0 - 0.10 * (i % 45), -4.0 + 0.10 * ((i // 45) % 80), 0.10 + 0.10 * (i // 3600)) for i in range(5000)]
        down = cockpit_streams.stratified_downsample_3d(board_pts + clutter_pts, max_points=1200, voxel_m=0.03)
        self.assertEqual(len(down), 1200)
        corridor_kept = [p for p in down if cockpit_streams._in_forward_target_corridor(p[0], p[1], p[2])]
        self.assertEqual(len(corridor_kept), len(board_pts))

        voxels_prio: dict = {}
        for f in range(6):
            hub._merge_stationary_voxels(voxels_prio, [[2.50, 0.0, 0.50], [2.50, 0.40, 0.80]], now=300.0 + f * 0.2)
            hub._merge_stationary_voxels(voxels_prio, [[-4.5 - 0.05 * (i % 20), -1.0 + 0.05 * (i // 20), 0.8] for i in range(60)], now=300.0 + f * 0.2)
        sel_prio = hub._select_stable_voxels(voxels_prio, frames=6, limit=10)
        self.assertEqual(len(sel_prio), 10)
        self.assertGreaterEqual(sum(1 for p in sel_prio if cockpit_streams._in_forward_target_corridor(*p)), 2)

    def test_sdd078_cpp_viz_consumer_zero_raw_subscriptions_and_rgb_decoupling(self) -> None:
        import json
        from types import SimpleNamespace
        old_env = os.environ.get("EDGE_USE_CPP_VIZ")
        os.environ["EDGE_USE_CPP_VIZ"] = "1"
        try:
            hub = cockpit_streams.CockpitStreamHub(node=None)
            self.assertTrue(hub._use_cpp_viz)
            payload = {
                "schema_version": 1,
                "engine": "cpp_O3",
                "proc_ms": 0.92,
                "stationary": True,
                "body_frame": "base_foot",
                "front_fresh": False,
                "rear_fresh": True,
                "rgb_fresh": True,
                "depth_fresh": True,
                "front_topic": "/livox/lidar_192_168_123_210",
                "rear_topic": "/livox/lidar_192_168_123_211",
                "rgb_topic": "/camera/camera/color/image_raw",
                "depth_topic": "/camera/camera/aligned_depth_to_color/image_raw",
                "d435_sectors_m": {"left": 0.5, "center": 1.2, "right": 0.7},
                "cloud_3d": [[-1.0, 0.2, 0.4, 1]],
                "cloud_3d_b64": cockpit_streams.encode_tagged_points_3d_i16_b64([[-1.0, 0.2, 0.4, 1]]),
                "rgb_preview": {
                    "width": 160,
                    "height": 120,
                    "source_width": 640,
                    "source_height": 480,
                    "stamp_ns": "1796365000000000000",
                    "topic": "/camera/camera/color/image_raw",
                    "bmp_base64": "Qk0=",
                },
                "colored_lidar_cloud": None,
            }
            hub._on_cpp_viz(SimpleNamespace(data=json.dumps(payload)))
            snap = {"sources": {}}
            out = hub.summary(snap)
            # Even when front LiDAR is offline, independent rgb_preview stays live while colored_lidar_cloud is None
            self.assertIsNone(out["colored_lidar_cloud"])
            self.assertIsNotNone(out["rgb_preview"])
            self.assertEqual(out["rgb_preview"]["bmp_base64"], "Qk0=")
            self.assertTrue(out["hotspots"]["d435"]["rgb_fresh"])
            self.assertFalse(out["hotspots"]["front_mid360"]["fresh"])
            self.assertTrue(out["hotspots"]["rear_mid360"]["fresh"])
            self.assertEqual(out["slam_map"]["viz_proc_ms"], 0.92)
            # Stale C++ viz (> 3.5s) clears cleanly without fabricating stale clouds or RGB
            hub._cpp_viz = (time.monotonic() - 5.0, payload)
            stale_out = hub.summary(snap)
            self.assertIsNone(stale_out["rgb_preview"])
            self.assertEqual(stale_out["cloud_3d"], [])
            self.assertFalse(stale_out["hotspots"]["d435"]["rgb_fresh"])

            # Zero-loss SHM pointer transport: tiny ROS notification + atomic RAM file read
            import tempfile
            old_allow = os.environ.get("EDGE_ALLOW_LOCAL_VIZ_SHM")
            os.environ["EDGE_ALLOW_LOCAL_VIZ_SHM"] = "1"
            try:
                with tempfile.TemporaryDirectory() as td:
                    shm_file = os.path.join(td, "edge_perception_viz.json")
                    with open(shm_file, "w", encoding="utf-8") as fh:
                        json.dump(payload, fh)
                    ptr = {"schema_version": 1, "transport": "shm", "shm_path": shm_file, "seq": 7, "proc_ms": 0.92}
                    hub._on_cpp_viz(SimpleNamespace(data=json.dumps(ptr)))
                    shm_out = hub.summary(snap)
                    self.assertIsNotNone(shm_out["rgb_preview"])
                    self.assertTrue(shm_out["hotspots"]["rear_mid360"]["fresh"])
                    self.assertEqual(hub._cpp_viz_shm_seq, 7)
                    # Expire SHM pointer (> 3.5s) -> cleanly clears without ghost frames
                    hub._cpp_viz_shm_ref = (time.monotonic() - 5.0, shm_file, 7)
                    shm_stale = hub.summary(snap)
                    self.assertIsNone(shm_stale["rgb_preview"])
                    self.assertEqual(shm_stale["cloud_3d_b64"], "")
            finally:
                if old_allow is None:
                    os.environ.pop("EDGE_ALLOW_LOCAL_VIZ_SHM", None)
                else:
                    os.environ["EDGE_ALLOW_LOCAL_VIZ_SHM"] = old_allow
        finally:
            if old_env is None:
                os.environ.pop("EDGE_USE_CPP_VIZ", None)
            else:
                os.environ["EDGE_USE_CPP_VIZ"] = old_env


if __name__ == "__main__":
    unittest.main()
