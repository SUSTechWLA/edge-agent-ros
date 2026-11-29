"""Unit & contract tests for SDD-065 FAST-LIVO2 + single-antenna RTK + asymmetric MID-360 fusion."""
from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

from agent.planning import local_plan, plan
from edge_contracts.gnss_enu import (
    SE2Transform,
    SingleAntennaRtkAligner,
    enu_to_lla,
    format_gngga,
    lla_to_enu,
    parse_rtk_gngga_json,
    snap_enu_to_walk_graph,
)
from perception.slam_map_builder import (
    build_semantic_map_from_point_cloud,
    load_colored_point_cloud,
)
from perception.livo_map_builder import build_semantic_map_from_livo_points
from perception.slam_gnss_bridge import fuse_asymmetric_lidars_to_scan


class FastLivo2RtkFusionTests(unittest.TestCase):
    ORIGIN = (52.002120, 4.371850, 2.40)

    def _make_rtk_msg(self, east_m: float, north_m: float, *, quality: int = 4, hdop: float = 0.7) -> str:
        lat, lon, alt = enu_to_lla(east_m, north_m, 0.3, self.ORIGIN)
        gga = format_gngga(lat, lon, alt, fix_quality=quality, satellites=22 if quality else 0, hdop=hdop)
        lla = [lat, lon, alt] if quality > 0 else [0.0, 0.0, 0.0]
        return json.dumps({"gngga": gga, "lla": lla})

    def test_ac1_rtk_gngga_validation_enu_roundtrip_and_single_antenna_alignment(self):
        # 1. Millimetre-accurate WGS84 <-> ENU round-trip across 400m campus scale
        lat, lon, alt = enu_to_lla(-242.5, -108.3, 1.25, self.ORIGIN)
        e, n, u = lla_to_enu(lat, lon, alt, self.ORIGIN)
        self.assertAlmostEqual(e, -242.5, places=3)
        self.assertAlmostEqual(n, -108.3, places=3)
        self.assertAlmostEqual(u, 1.25, places=3)

        # 2. Tampered checksum or spoofed lla mismatch is rejected fail-closed
        valid_msg = self._make_rtk_msg(12.0, -4.0, quality=4)
        obs = parse_rtk_gngga_json(valid_msg)
        self.assertTrue(obs.admitted_tight)
        self.assertEqual(obs.quality_label, "RTK_FIXED")

        bad_crc = valid_msg[:-5] + 'FF"}'
        with self.assertRaises(ValueError):
            parse_rtk_gngga_json(bad_crc)

        data = json.loads(valid_msg)
        data["lla"][0] += 0.01  # Spoofed mismatch against $GNGGA
        with self.assertRaises(ValueError):
            parse_rtk_gngga_json(json.dumps(data))

        # 3. Single-antenna trajectory alignment solves rotated odom & holds zero jump indoors
        true_tf = SE2Transform(tx=3.40, ty=-2.10, yaw=math.radians(23.5))
        inv_tf = true_tf.inverse()
        aligner = SingleAntennaRtkAligner(self.ORIGIN, lever_arm_xy=(-0.08, 0.0), min_span_m=1.2)
        self.assertFalse(aligner.aligned)

        for step in range(10):
            map_x = 8.5 + step * 0.35
            map_y = -1.2 + 0.15 * math.sin(step * 0.4)
            map_yaw = 0.12
            odom_pose = inv_tf.apply_pose({"x": map_x, "y": map_y, "yaw": map_yaw})
            # RTK antenna position in map frame (including lever arm)
            ant_e = map_x + math.cos(map_yaw) * (-0.08)
            ant_n = map_y + math.sin(map_yaw) * (-0.08)
            rtk_obs = parse_rtk_gngga_json(self._make_rtk_msg(ant_e, ant_n, quality=4))
            aligner.observe_rtk(rtk_obs, odom_x=odom_pose["x"], odom_y=odom_pose["y"], odom_yaw=odom_pose["yaw"])

        self.assertTrue(aligner.aligned)
        self.assertEqual(aligner.mode, "RTK_FIXED")
        self.assertLess(abs(math.degrees(aligner.t_map_odom.yaw - true_tf.yaw)), 1.0)
        recovered = aligner.t_map_odom.apply_point(inv_tf.apply_point([11.5, -1.0]))
        self.assertLess(math.dist(recovered, [11.5, -1.0]), 0.05)

        # Entering indoor foyer (fix_quality=0) causes ZERO pose jump in T_map_odom
        before_indoor = aligner.t_map_odom.to_list()
        indoor_obs = parse_rtk_gngga_json(self._make_rtk_msg(0.0, 0.0, quality=0))
        aligner.observe_rtk(indoor_obs, odom_x=5.0, odom_y=1.0, odom_yaw=0.0)
        self.assertEqual(aligner.mode, "INDOOR_ODOM_HOLD")
        self.assertEqual(aligner.t_map_odom.to_list(), before_indoor)

    def test_ac2_livo_colored_pcd_semantic_builder_and_asymmetric_dual_mid360(self):
        # 1. Rear MID-360 is strictly rejected from global SLAM map building
        with tempfile.TemporaryDirectory() as tmp:
            pcd_path = Path(tmp) / "campus_livo.pcd"
            lines = [
                "# .PCD v0.7 - FAST-LIVO2 colored cloud",
                "VERSION 0.7",
                "FIELDS x y z rgb",
                "SIZE 4 4 4 4",
                "TYPE F F F F",
                "COUNT 1 1 1 1",
            ]
            pts = []
            # Smooth paved walkway at y in [-1.0, 0.0], z=0.0, plus indoor ceiling at z=2.40m (must NOT block floor!)
            # Curb step (+0.10m) at y in [0.0, 1.0] (steppable ~0.45 -> LingAo blocked, Go2 quadruped admitted!)
            # Wall at x=1.8m (z=0.0..1.2m -> geometric obstacle cell=100)
            for ix in range(20):
                for iy in range(20):
                    x = ix * 0.10 + 0.05
                    y = -1.0 + iy * 0.10 + 0.05
                    if ix == 18:
                        for h in (0.0, 0.35, 0.85):
                            rgb_f = struct.unpack("<f", struct.pack("<I", 0x903030))[0]
                            pts.append((x, y, h, rgb_f))
                    elif y < 0.0:
                        rgb_f = struct.unpack("<f", struct.pack("<I", 0x708078))[0]
                        pts.append((x, y, 0.0, rgb_f))
                        pts.append((x, y, 2.40, rgb_f))  # Indoor ceiling return!
                    else:
                        rgb_f = struct.unpack("<f", struct.pack("<I", 0xA09060))[0]
                        pts.append((x, y, 0.10, rgb_f))
            lines.append(f"WIDTH {len(pts)}")
            lines.append("HEIGHT 1")
            lines.append(f"POINTS {len(pts)}")
            lines.append("DATA ascii")
            for x, y, z, c in pts:
                lines.append(f"{x:.4f} {y:.4f} {z:.4f} {c:.8e}")
            pcd_path.write_text("\n".join(lines) + "\n", encoding="ascii")

            with self.assertRaisesRegex(ValueError, "sensor_not_slam_eligible"):
                load_colored_point_cloud(pcd_path, source_sensor="rear_mid360", slam_eligible=False)

            cloud = load_colored_point_cloud(pcd_path, source_sensor="front_mid360", slam_eligible=True)
            out_dir = Path(tmp) / "published"
            built = build_semantic_map_from_point_cloud(
                cloud,
                bounds=(0.0, -1.0, 2.0, 1.0),
                resolution_m=0.10,
                detections_3d=[{"id": "place.foyer_sign", "label": "一楼实验大厅", "position_m": [0.6, -0.5, 1.1]}],
                output_dir=out_dir,
                metadata={"stamp_ns": 1795770000000000000},
            )
            self.assertIs(build_semantic_map_from_livo_points, build_semantic_map_from_point_cloud)
            self.assertTrue((out_dir / "orthophoto.png").is_file())
            self.assertTrue((out_dir / "map.pgm").is_file())
            grid = built["grid"]
            layers = built["semantic_layers"]
            width = grid["width"]
            # Paved floor under 2.4m ceiling is FREE (0) and steppable == 1.0
            paved_idx = 3 * width + 5
            self.assertEqual(grid["cells"][paved_idx], 0)
            self.assertEqual(layers["steppable"][paved_idx], 1.0)
            # Wall column ix=18 is geometric obstacle (100)
            self.assertEqual(grid["cells"][5 * width + 18], 100)
            # Boundary row y=0 (iy=9/10) has 10cm curb step -> steppable == 0.45 (< 0.70 LingAo, >= 0.35 Go2!)
            curb_idx = 10 * width + 5
            self.assertEqual(grid["cells"][curb_idx], 0)
            self.assertAlmostEqual(layers["steppable"][curb_idx], 0.45, places=2)

        # 2. Rear MID-360 (yaw=180 deg) detects rear obstacle at (-1.2m, 0.0m, 0.25m) in 360-deg safety scan
        rear_obstacle_in_sensor = [(1.03, 0.11, 0.0)]  # +1.03m forward in rear_mid360 == -1.20m behind base_foot!
        scan_ranges = fuse_asymmetric_lidars_to_scan([], rear_obstacle_in_sensor, num_bins=360)
        # Bin 0 corresponds to angle -pi (directly behind robot)
        rear_sector = scan_ranges[:5] + scan_ranges[-5:]
        self.assertLess(min(rear_sector), 1.30)

    def test_ac3_gnss_walk_graph_snapping_and_natural_language_routing(self):
        walk_graph = {
            "nodes": {"n0": [0.0, 0.0], "n1": [12.0, 0.0], "n2": [12.0, -13.0]},
            "edges": [
                {"from": "n0", "to": "n1", "surface": "paved", "steppable": 1.0},
                {"from": "n1", "to": "n2", "surface": "paved", "steppable": 1.0},
            ],
        }
        # Point 2.4m off terrace walkway snaps cleanly
        ok_snap = snap_enu_to_walk_graph(12.0, -8.0, walk_graph, min_steppable=0.70, max_snap_m=12.0)
        self.assertTrue(ok_snap["admitted"])
        self.assertEqual(ok_snap["snapped_xy"], [12.0, -8.0])

        # Point 35m inside a building / lake is rejected zero-motion
        bad_snap = snap_enu_to_walk_graph(50.0, 45.0, walk_graph, min_steppable=0.70, max_snap_m=12.0)
        self.assertFalse(bad_snap["admitted"])
        self.assertEqual(bad_snap["reason"], "gnss_off_network")

        # Natural-language planner routes GNSS utterances to navigate_survey_place instead of indoor inspect
        caps = {
            "navigate_survey_place": {
                "id": "navigate_survey_place",
                "version": "4",
                "effect": "idempotent",
                "description": "导航",
                "parameters": {"place": "string"},
                "utterances": ["前往{place}", "依次前往{place}"],
            }
        }
        lat, lon, _ = enu_to_lla(12.0, -8.0, 0.0, self.ORIGIN)
        utterance = f"依次前往校园前广场、GPS({lat:.6f}, {lon:.6f})"
        steps = local_plan(utterance, caps)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["tool"], "navigate_survey_place")
        self.assertIn("GPS(", steps[0]["args"]["place"])
        provider, validated = plan(utterance, caps)
        self.assertEqual(provider, "local")
        self.assertEqual(validated[0]["tool"], "navigate_survey_place")

    def test_sanitized_vehicle1_profile_contains_no_private_credentials(self):
        profile_path = Path(__file__).resolve().parents[1] / "scene/campus_large/navigation/lingao-vehicle1-mid360.json"
        raw = profile_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        self.assertEqual(data["footprint_id"], "lingao.vehicle1.mid360_4wd")
        self.assertTrue(data["sensors"]["front_mid360"]["slam_eligible"])
        self.assertFalse(data["sensors"]["rear_mid360"]["slam_eligible"])
        self.assertTrue(data["sensors"]["rear_mid360"]["obstacle_only"])
        self.assertNotIn("cxuj", raw)
        self.assertNotIn("cm22", raw)


if __name__ == "__main__":
    unittest.main()
