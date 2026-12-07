"""SDD-075 AC-1..AC-3: All-condition indoor/outdoor FAST-LIVO2 + GPS relocalization, Stage 1->2 manual HD map, and Stage 3 dual-frame navigation."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from edge_contracts.calibration_registry import (
    build_active_calibration_record,
    validate_active_calibration_record,
    write_active_calibration,
)
from edge_contracts.gnss_enu import (
    SE2Transform,
    enu_to_lla,
    format_gngga,
    parse_navsatfix_observation,
    parse_rtk_gngga_json,
    wrap_angle,
)
from edge_contracts.gnss_relocalization import (
    EpochContinuousOdomFuser,
    GnssSlamFusionEngine,
    StructuralScanMatcher,
    evaluate_scan_observability,
    load_warm_pose_cache,
    plan_relocalization_bootstrap_vector,
    save_warm_pose_cache,
    scan_ranges_to_base_points,
)
from edge_contracts.hd_map_tiles import compile_fastlivo2_gnss_hd_map
from exploration.corridor_review import review_corridor
from exploration.survey_providers import Handler, MapStore, PreviewHTTP, route
from exploration.survey_semantic import assess_semantics, resolve_place
from exploration.survey_session import CORRIDOR, FRONTIER, LOAD, PUBLISH, RESOLVE, ROUTE, SEMANTIC, TOPOLOGY_PATROL, Survey
from exploration.survey_strategy import frontier
from navigation.topological_patrol import plan_topological_patrol
from perception.manual_hd_map import (
    build_manual_hd_publication_payload,
    publish_hd_map_to_services,
)
from perception.slam_gnss_bridge import build_localization_status_payload

ORIGIN_LLA = (31.280000, 121.500000, 5.0)


def _raycast_2d_scan(
    robot_xy_yaw: tuple[float, float, float],
    segments: list[tuple[float, float, float, float]],
    *,
    num_bins: int = 360,
    range_max_m: float = 20.0,
) -> dict:
    rx, ry, ryaw = robot_xy_yaw
    # Sensor origin at +0.08m forward in base_foot
    sx_w = rx + 0.08 * math.cos(ryaw)
    sy_w = ry + 0.08 * math.sin(ryaw)
    angle_min = -math.pi
    angle_inc = (2.0 * math.pi) / num_bins
    ranges: list[float] = []
    for i in range(num_bins):
        ang = ryaw + angle_min + i * angle_inc
        dx, dy = math.cos(ang), math.sin(ang)
        best = range_max_m
        for x1, y1, x2, y2 in segments:
            seg_x, seg_y = x2 - x1, y2 - y1
            denom = dx * seg_y - dy * seg_x
            if abs(denom) < 1e-9:
                continue
            t = ((x1 - sx_w) * seg_y - (y1 - sy_w) * seg_x) / denom
            u = ((x1 - sx_w) * dy - (y1 - sy_w) * dx) / denom
            if 0.08 <= t < best and 0.0 <= u <= 1.0:
                best = t
        ranges.append(round(best, 3))
    return {
        "angle_min": angle_min,
        "angle_increment": angle_inc,
        "range_min": 0.10,
        "range_max": range_max_m,
        "ranges": ranges,
    }


def _make_grid_from_segments(
    bounds: tuple[float, float, float, float],
    res: float,
    segments: list[tuple[float, float, float, float]],
    *,
    frame: str = "map",
) -> dict:
    x0, y0, x1, y1 = bounds
    w = int(round((x1 - x0) / res))
    h = int(round((y1 - y0) / res))
    cells = [0] * (w * h)
    for x_a, y_a, x_b, y_b in segments:
        length = math.hypot(x_b - x_a, y_b - y_a)
        steps = max(2, int(math.ceil(length / (res * 0.4))))
        for k in range(steps + 1):
            px = x_a + (x_b - x_a) * (k / steps)
            py = y_a + (y_b - y_a) * (k / steps)
            cx = int(math.floor((px - x0) / res))
            cy = int(math.floor((py - y0) / res))
            if 0 <= cx < w and 0 <= cy < h:
                cells[cy * w + cx] = 100
    return {
        "frame": frame,
        "width": w,
        "height": h,
        "resolution": res,
        "origin": [x0, y0, 0.0],
        "cells": cells,
    }


def _write_ascii_pcd(path: Path, points_xyzrgb: list[tuple[float, float, float, int, int, int]]) -> None:
    lines = [
        "# .PCD v0.7",
        "VERSION 0.7",
        "FIELDS x y z rgb",
        "SIZE 4 4 4 4",
        "TYPE F F F U",
        "COUNT 1 1 1 1",
        f"WIDTH {len(points_xyzrgb)}",
        "HEIGHT 1",
        "VIEWPOINT 0 0 0 1 0 0 0",
        f"POINTS {len(points_xyzrgb)}",
        "DATA ascii",
    ]
    for x, y, z, r, g, b in points_xyzrgb:
        rgb_u32 = ((int(r) & 0xFF) << 16) | ((int(g) & 0xFF) << 8) | (int(b) & 0xFF)
        lines.append(f"{x:.4f} {y:.4f} {z:.4f} {rgb_u32}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_stage1_calibration(robot_id: str = "lingao-orin-nx") -> dict:
    return build_active_calibration_record(
        calibration_revision="cal.sdd075.stage1",
        robot_id=robot_id,
        environment="hardware",
        transforms={
            "front_mid360": {
                "parent_frame": "camera_color_optical_frame",
                "child_frame": "front_mid360",
                "translation_m": [0.08, 0.0, 0.08],
                "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
            },
        },
        camera_intrinsics={
            "width": 640,
            "height": 480,
            "fx": 605.2,
            "fy": 605.0,
            "cx": 320.5,
            "cy": 240.2,
            "distortion_model": "plumb_bob",
            "d": [0.0, 0.0, 0.0, 0.0, 0.0],
        },
        gnss_extrinsics={
            "sensor_id": "gnss_primary",
            "parent_frame": "base_foot",
            "lever_arm_m": [-0.08, 0.0, 0.32],
            "lever_arm_std_m": 0.015,
            "dual_antenna": False,
        },
        published_at_unix=1_733_200_000.0,
        verified=True,
    )


class _SimHardwareRover:
    """In-memory deterministic rover stub exercising Survey's full RELOCALIZING -> NAVIGATING loop."""

    def __init__(self, *, true_pose_map: list[float], engine: GnssSlamFusionEngine, walls: list[tuple[float, float, float, float]], gnss_enabled: bool = True):
        self.true_x, self.true_y, self.true_yaw = (float(v) for v in true_pose_map)
        self.t_true_mo = SE2Transform(self.true_x, self.true_y, self.true_yaw)
        self.odom_x = 0.0
        self.odom_y = 0.0
        self.odom_yaw = 0.0
        self.engine = engine
        self.walls = walls
        self.stamp_ns = 1_733_200_000_000_000_000
        self.dispatched_ops: list[tuple[str, object]] = []
        self.missions: dict[str, SimpleNamespace] = {}
        self.motion_events: list[dict] = []
        self.action_results: dict[str, dict] = {}
        self.gnss_enabled = bool(gnss_enabled)
        self.gnss_quality = 4
        self._step_sensor_feeds()

    def _step_sensor_feeds(self):
        self.stamp_ns += 100_000_000
        self.engine.step_odometry(self.odom_x, self.odom_y, self.odom_yaw)
        if self.gnss_enabled:
            lx, ly = self.engine.lever_arm_xy
            ant_e = self.true_x + math.cos(self.true_yaw) * lx - math.sin(self.true_yaw) * ly
            ant_n = self.true_y + math.sin(self.true_yaw) * lx + math.cos(self.true_yaw) * ly
            lat, lon, alt = enu_to_lla(ant_e, ant_n, ORIGIN_LLA[2], ORIGIN_LLA)
            gga = format_gngga(lat, lon, alt, fix_quality=self.gnss_quality, satellites=20, hdop=0.7)
            obs = parse_rtk_gngga_json(gga)
            self.engine.observe_rtk(obs, odom_x=self.odom_x, odom_y=self.odom_y, odom_yaw=self.odom_yaw)
        self._latest_scan = _raycast_2d_scan((self.true_x, self.true_y, self.true_yaw), self.walls, range_max_m=18.0)

    def spin(self):
        pass

    def latest_raw_scan(self):
        return self._latest_scan

    def snapshot(self):
        self.stamp_ns += 50_000_000
        res = 0.20
        w = h = 120
        ox = round(self.odom_x - 12.0, 2)
        oy = round(self.odom_y - 12.0, 2)
        t_om_true = self.t_true_mo.inverse()
        odom_walls = []
        for x1, y1, x2, y2 in self.walls:
            ax, ay = t_om_true.apply_point([x1, y1])
            bx, by = t_om_true.apply_point([x2, y2])
            odom_walls.append((ax, ay, bx, by))
        grid = _make_grid_from_segments((ox, oy, ox + w * res, oy + h * res), res, odom_walls, frame="odom")
        odom_pose = {
            "x": round(self.odom_x, 4),
            "y": round(self.odom_y, 4),
            "yaw": round(self.odom_yaw, 4),
            "frame": "odom",
            "child_frame": "base_foot",
            "speed": 0.0,
            "yaw_rate": 0.0,
        }
        loc_payload = build_localization_status_payload(
            self.engine,
            stamp_ns=self.stamp_ns,
            front_fresh=True,
            d435_fresh=True,
            rear_fresh=True,
            odom_pose=odom_pose,
            slam_backend="fast_livo2",
        )
        basis = dict(odom_epoch="sim-episode-1",odom_boot_id="sim-boot",tracking_frame="odom",
                     robot_base_frame="base_foot",tracking_source_gid="sim-pose-writer")
        loc_payload.update(basis,global_frame="map",enu_origin=list(ORIGIN_LLA),localization_source_gid="sim-gnss-writer",
                           alignment_map_ref=self.map_ref,tracking_stamp_ns=self.stamp_ns)
        return {
            "stamp": self.stamp_ns,
            "grid": grid,
            "pose": odom_pose,
            "scan_m": min(self._latest_scan["ranges"]),
            "scan_stamp_ns": self.stamp_ns,
            "pose_stamp_ns": self.stamp_ns,
            "localization": loc_payload,
            "base_tracking":{**basis,"stamp_ns":self.stamp_ns,"status_gid":"sim-status-writer"},
            "local_observation": None,
        }

    def _move_odom_along(self, waypoints: list[list[float]]):
        for gx, gy in waypoints:
            dx = gx - self.odom_x
            dy = gy - self.odom_y
            dist = math.hypot(dx, dy)
            if dist > 1e-4:
                self.odom_yaw = math.atan2(dy, dx)
            steps = max(2, int(math.ceil(dist / 0.20)))
            sx, sy = self.odom_x, self.odom_y
            for k in range(1, steps + 1):
                self.odom_x = sx + dx * (k / steps)
                self.odom_y = sy + dy * (k / steps)
                mp = self.t_true_mo.apply_pose({"x": self.odom_x, "y": self.odom_y, "yaw": self.odom_yaw})
                self.true_x, self.true_y, self.true_yaw = mp["x"], mp["y"], mp["yaw"]
                self._step_sensor_feeds()

    def dispatch(self, op_id: str, goal: list[float]):
        self.dispatched_ops.append((op_id, list(goal)))
        self._move_odom_along([goal])
        self.missions[op_id] = SimpleNamespace(
            found=True,
            state="SUCCEEDED",
            verified_count=1,
            detail="arrived",
            evidence=[SimpleNamespace(x=self.odom_x, y=self.odom_y)],
        )
        return SimpleNamespace(accepted=True, detail="accepted")

    def dispatch_path(self, op_id: str, points: list[list[float]]):
        self.dispatched_ops.append((op_id, [list(p) for p in points]))
        self._move_odom_along(points[1:])
        self.missions[op_id] = SimpleNamespace(
            found=True,
            state="SUCCEEDED",
            verified_count=1,
            detail="arrived",
            evidence=[SimpleNamespace(x=self.odom_x, y=self.odom_y)],
        )
        return SimpleNamespace(accepted=True, detail="accepted")

    def status(self, op_id: str):
        return self.missions.get(op_id, SimpleNamespace(found=False, state="UNKNOWN", verified_count=0, evidence=[], detail=""))

    def stop(self, op_id: str):
        return True


class OutdoorGnssRelocalizationTests(unittest.TestCase):
    def test_sparse_mapping_never_infers_a_floor_from_a_route_marker_or_ceiling(self):
        from edge_contracts.hd_map_tiles import _decode_tile_arrays
        from edge_contracts.occupancy import Grid
        poses = [{"stamp_s":100+i*.2,"x":i*.25,"y":0.,"yaw":0.} for i in range(33)]
        fixes = []
        for p in poses:
            lat,lon,alt = enu_to_lla(p["x"]-.08,0.,5.,ORIGIN_LLA)
            fixes.append(dict(stamp_s=p["stamp_s"],latitude=lat,longitude=lon,altitude=alt,fix_quality=4))
        cfg = dict(poses_odom=poses,gnss_samples=fixes,origin_lla=ORIGIN_LLA,require_verified_calibration=True,
                   calibration_record_or_path=_build_stage1_calibration())
        for z,expected in ((None,-1),(2.5,-1),(-.5,-1),(.65,100),(0.,0)):
            points = [] if z is None else [(4.03,3.04,z)]
            pub=build_manual_hd_publication_payload(**cfg,points_livo_frame=points)
            grid=Grid(pub["grid"])
            self.assertEqual(grid.cells[grid.index([4.03,1.40])],-1)
            self.assertEqual(grid.cells[grid.index([4.03,3.04])],expected)
            doc=pub["hd_tiles"]
            if z is None:
                self.assertTrue(all(0 not in _decode_tile_arrays(v,doc["tile_cells"]**2)[0] for v in doc["tiles"].values()))
        recal=dict(cfg["calibration_record_or_path"])
        del recal["gnss_extrinsics"]
        with self.assertRaisesRegex(ValueError,"verified_gnss_lever_arm_required"):
            build_manual_hd_publication_payload(**{**cfg,"calibration_record_or_path":recal})

    def test_coarse_occupancy_covers_all_fine_cells_and_prefers_obstacles(self):
        from edge_contracts.hd_map_tiles import _encode_tile_arrays,extract_corridor_subgrid
        from edge_contracts.occupancy import Grid
        for exceptional,expected in ((0,0),(-1,-1),(100,100)):
            cells=[0]*4096
            cells[65]=exceptional
            tiles={"0,0":_encode_tile_arrays(cells,[0]*4096)}
            doc=dict(tile_resolution_m=.15,tile_cells=64,origin_xy=[0.,0.],tiles=tiles)
            grid=Grid(extract_corridor_subgrid(doc,bounds=[0,0,4.8,4.8],corridor_bounds=[0,0,4.8,4.8],
                      override_resolution_m=.6,locomotion_profile="lingao_wheeled",frame="map")["grid"])
            self.assertEqual(grid.cells[grid.index([.225,.225])],expected)

    def test_alignment_requires_finite_transform_exact_subject_and_records_only_measured_uncertainty(self):
        from exploration.survey_session import _frames_compatible
        basis=dict(tracking_frame="explore_odom",robot_base_frame="base_foot",odom_boot_id="boot",odom_epoch="epoch",
                   tracking_source_gid="base-writer")
        ref=dict(id="saved-hd",revision="a"*64,frame="map")
        src=dict(map_ref=ref,enu_origin=list(ORIGIN_LLA))
        loc=dict(basis,global_frame="map",aligned=True,enu_origin=list(ORIGIN_LLA),alignment_map_ref=ref,localization_source_gid="sim-gnss-writer",
                 t_map_odom=[1.,2.,.5],tracking_stamp_ns=1_000_000_000)
        with tempfile.TemporaryDirectory() as td:
            survey=Survey(object(),{},Path(td)/"tasks.json",td,"unused")
            for i,delta in enumerate(({},dict(t_map_odom=[1,"bad",3]),dict(t_map_odom=[math.nan,0,0]),
                       dict(alignment_map_ref=None),dict(enu_origin=[30.,122.,5.]),dict(odom_epoch="other"),
                       dict(tracking_source_gid="other"),dict(tracking_frame="odom"),dict(tracking_stamp_ns=1))):
                row=survey.create(str(i),f"{i}/step/1","align",{},"relocalize","known",version="1")
                snap=dict(localization={**loc,**delta},grid={"frame":"explore_odom"},
                          pose={"x":0.,"y":0.,"yaw":0.,"frame":"explore_odom","child_frame":"base_foot"},
                          pose_stamp_ns=1_000_000_000,base_tracking={**basis,"stamp_ns":1_000_000_000,"status_gid":"status-writer"})
                result=survey._ensure_global_relocalized(row,snap,src)
                if delta:
                    self.assertEqual(result,"blocked",delta)
                    self.assertNotIn("relocalization_receipt",row)
                else:
                    self.assertTrue(_frames_compatible("map",snap,row))
                    self.assertEqual(result,"aligned")
                    self.assertIsNone(row["relocalization_receipt"]["pos_std_m"])
                    self.assertIsNone(row["relocalization_receipt"]["yaw_std_deg"])

    def test_registration_preserves_inflight_task_and_same_operation_after_other_promote(self):
        grid=dict(frame="map",width=4,height=4,origin=[0.,0.,0.],resolution=.1,cells=[-1]*16)
        pub=dict(map_id="collision",operation_id="synthetic-publish",robot_id="sim",calibration_id="fixture",
                 stamp_ns=1,state="PARTIAL",reason="synthetic",grid=grid,semantic=[])
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            store=MapStore(root/"maps")
            def open_survey():
                s=Survey(object(),{},root/"rows.json",root,"unused")
                s.service=lambda row,name,body:store.load(body)
                return s
            survey=open_survey()
            row=survey.create("collision","collision/step/1","navigate",{},"navigate","point",version="6")
            row.update(status="RUNNING",active={"id":"collision/leg/2"})
            survey.save()
            first=store.publish(pub)["map_ref"]
            second=store.publish({**pub,"map_id":"second","operation_id":"second"})["map_ref"]
            request=dict(operation_id="register-A",map_ref=first,promote=True)
            reply=survey.register_hd_map(request)
            survey.register_hd_map(dict(operation_id="register-B",map_ref=second,promote=True))
            survey=open_survey()
            self.assertEqual(survey.register_hd_map(request),reply)
            self.assertEqual(survey.rows["collision"]["active"]["id"],"collision/leg/2")
            self.assertEqual(survey._active_map_source({})[0]["map_ref"],second)
            self.assertEqual(survey._active_map_source({"map_ref":first})[0]["map_ref"],first)
            with self.assertRaisesRegex(ValueError,"map_registration_operation_conflict"):
                survey.register_hd_map({**request,"map_ref":second})

    def test_ac1_multi_grade_gnss_navsatfix_and_lever_arm_provenance(self):
        cal = _build_stage1_calibration()
        validated = validate_active_calibration_record(cal)
        self.assertEqual(validated["gnss_extrinsics"]["lever_arm_m"], [-0.08, 0.0, 0.32])
        self.assertFalse(validated["gnss_extrinsics"]["dual_antenna"])

        # Raw NMEA $GNGGA fallback + coarse SINGLE admission
        lat_d, lon_d, alt_d = enu_to_lla(15.0, -8.0, ORIGIN_LLA[2], ORIGIN_LLA)
        raw_gga_single = format_gngga(lat_d, lon_d, alt_d, fix_quality=1, satellites=12, hdop=0.9)
        parsed_nmea = parse_rtk_gngga_json(raw_gga_single)
        self.assertFalse(parsed_nmea.admitted_tight)
        self.assertTrue(parsed_nmea.admitted_coarse)
        self.assertEqual(parsed_nmea.quality_label, "SINGLE")
        self.assertGreater(parsed_nmea.pos_std_m, 1.0)

        # Standard sensor_msgs/NavSatFix normalization
        fix_obs = parse_navsatfix_observation(
            status=2,
            latitude=lat_d,
            longitude=lon_d,
            altitude=alt_d,
            position_covariance=(0.0009, 0.0, 0.0, 0.0, 0.0009, 0.0, 0.0, 0.0, 0.0025),
            position_covariance_type=2,
            heading_rad=0.52,
            heading_std_rad=0.02,
        )
        self.assertFalse(fix_obs.admitted_tight)
        self.assertTrue(fix_obs.admitted_coarse)
        self.assertAlmostEqual(fix_obs.pos_std_m, 0.03, places=3)
        self.assertAlmostEqual(fix_obs.heading_rad, 0.52, places=3)

    def test_ac1_all_five_relocalization_modes_and_open_field_safety(self):
        l_walls = [
            (-8.0, -4.0, 4.0, -4.0),   # south wall (12m)
            (-8.0, -4.0, -8.0, 5.0),   # west wall (9m)
            (-8.0, 5.0, -1.0, 5.0),    # north partial wall (7m)
            (-3.0, 0.5, -1.8, 0.5),    # asymmetric interior pillar
            (-3.0, 0.5, -3.0, 1.9),
        ]
        prior_grid = _make_grid_from_segments((-12.0, -8.0, 12.0, 10.0), 0.15, l_walls, frame="map")
        indoor_anchors = [[-5.0, -1.0], [-5.0, 2.5], [-0.5, -1.5]]
        matcher = StructuralScanMatcher(prior_grid, indoor_anchors=indoor_anchors)

        # --- Mode 1: Dual-antenna GNSS instant 0-motion relocalization with lever arm ---
        eng_dual = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(-0.10, 0.05))
        true_tf = SE2Transform(48.5, -26.2, 0.85)
        ant_e, ant_n = true_tf.apply_point([-0.10, 0.05])
        lat1, lon1, alt1 = enu_to_lla(ant_e, ant_n, ORIGIN_LLA[2], ORIGIN_LLA)
        obs_dual = parse_navsatfix_observation(
            status=2, latitude=lat1, longitude=lon1, altitude=alt1,
            position_covariance=(0.0004, 0, 0, 0, 0.0004, 0, 0, 0, 0.001),
            position_covariance_type=2,
            heading_rad=0.85, heading_std_rad=0.015,
        )
        eng_dual.observe_rtk(obs_dual, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
        self.assertTrue(eng_dual.aligned)
        self.assertEqual(eng_dual.reloc_method, "GNSS_DUAL_HEADING_INSTANT")
        self.assertLess(math.hypot(eng_dual.t_map_odom.tx - 48.5, eng_dual.t_map_odom.ty - (-26.2)), 0.02)
        self.assertLess(abs(wrap_angle(eng_dual.t_map_odom.yaw - 0.85)), math.radians(0.5))

        # --- Mode 2: Warm-start pose cache instant verification vs displaced rejection ---
        with tempfile.TemporaryDirectory() as td:
            cache_file = Path(td) / "warm_pose.json"
            save_warm_pose_cache(
                cache_file,
                map_x=48.5, map_y=-26.2, map_yaw=0.85,
                origin_lla=ORIGIN_LLA,
                map_id="sdd075-map",
            )
            cached = load_warm_pose_cache(cache_file)
            self.assertIsNotNone(cached)

            # Displaced robot (6m away) must NOT false-lock warm cache
            eng_displaced = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(-0.10, 0.05), warm_pose=cached)
            lat_far, lon_far, alt_far = enu_to_lla(54.5, -26.2, ORIGIN_LLA[2], ORIGIN_LLA)
            obs_far = parse_rtk_gngga_json(format_gngga(lat_far, lon_far, alt_far, fix_quality=4))
            eng_displaced.observe_rtk(obs_far, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
            self.assertFalse(eng_displaced.aligned)

            # The same parking spot cannot verify the heading of a single-antenna robot.
            eng_warm = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(-0.10, 0.05), warm_pose=cached)
            obs_same = parse_rtk_gngga_json(format_gngga(lat1, lon1, alt1, fix_quality=4))
            eng_warm.observe_rtk(obs_same, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
            self.assertFalse(eng_warm.aligned)

        # --- Mode 3: Barren open-field degenerate rejection vs GPS-seeded scan lock ---
        barren_scan = _raycast_2d_scan((60.0, 60.0, 0.4), l_walls, range_max_m=20.0)
        barren_pts = scan_ranges_to_base_points(barren_scan["ranges"], max_range_m=15.0)
        obs_barren = evaluate_scan_observability(barren_pts)
        self.assertFalse(obs_barren.observable)
        self.assertEqual(obs_barren.reason, "degenerate_open_field")

        eng_scan = GnssSlamFusionEngine(ORIGIN_LLA, structural_matcher=matcher)
        lat_s, lon_s, alt_s = enu_to_lla(-5.2, -1.3, ORIGIN_LLA[2], ORIGIN_LLA)
        obs_float = parse_rtk_gngga_json(format_gngga(lat_s, lon_s, alt_s, fix_quality=5, hdop=1.1))
        eng_scan.observe_rtk(obs_float, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
        self.assertFalse(eng_scan.aligned)

        scan_near_wall = _raycast_2d_scan((-5.2, -1.3, -0.62), l_walls, range_max_m=18.0)
        near_pts = scan_ranges_to_base_points(scan_near_wall["ranges"], max_range_m=15.0)
        res_m3 = eng_scan.try_scan_relocalization_or_refine(near_pts, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
        self.assertIsNotNone(res_m3)
        self.assertTrue(res_m3.admitted, res_m3)
        self.assertTrue(eng_scan.aligned)
        self.assertEqual(eng_scan.reloc_method, "GNSS_SEEDED_LIVO_SCAN_LOCK")
        self.assertLess(math.hypot(eng_scan.t_map_odom.tx - (-5.2), eng_scan.t_map_odom.ty - (-1.3)), 0.14)
        self.assertLess(abs(wrap_angle(eng_scan.t_map_odom.yaw - (-0.62))), math.radians(2.5))

        # --- Mode 4: Barren open-field single-antenna short baseline + clear-sector vector ---
        front_blocked_scan = _raycast_2d_scan((0.0, 0.0, 0.0), [(0.75, -1.2, 0.75, 1.2)], range_max_m=18.0)
        boot_vec = plan_relocalization_bootstrap_vector(
            odom_x=0.0, odom_y=0.0, odom_yaw=0.0,
            scan_ranges=front_blocked_scan["ranges"],
            grid_dict=_make_grid_from_segments((-3.,-3.,3.,3.),.1,[(.75,-1.2,.75,1.2)],frame="odom"),
            bootstrap_dist_m=1.05,
        )
        self.assertIsNotNone(boot_vec)
        self.assertGreaterEqual(abs(boot_vec["relative_heading_deg"]), 40.0, "Must steer clear of front obstacle at x=0.75m")

        eng_rtk_short = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(0.0, 0.0))
        true_open = SE2Transform(-55.0, 38.0, 1.10)
        # Slow-acceleration 0.04m increments (4cm < 8cm stationary radius) must NOT drag samples[0] forward!
        for i in range(26):
            ox = 0.04 * i  # 0.0 -> 1.00 m baseline in fine 4cm steps
            mx, my = true_open.apply_point([ox, 0.0])
            lat_i, lon_i, alt_i = enu_to_lla(mx, my, ORIGIN_LLA[2], ORIGIN_LLA)
            obs_i = parse_rtk_gngga_json(format_gngga(lat_i, lon_i, alt_i, fix_quality=4))
            eng_rtk_short.observe_rtk(obs_i, odom_x=ox, odom_y=0.0, odom_yaw=0.0)
        self.assertTrue(eng_rtk_short.aligned)
        self.assertEqual(eng_rtk_short.reloc_method, "GNSS_ACTIVE_SHORT_BASELINE")
        self.assertLess(math.hypot(eng_rtk_short.t_map_odom.tx - (-55.0), eng_rtk_short.t_map_odom.ty - 38.0), 0.05)
        self.assertLess(abs(wrap_angle(eng_rtk_short.t_map_odom.yaw - 1.10)), math.radians(1.2))

        # RTK_FLOAT requires a longer (>=1.25m) baseline before locking yaw
        eng_flt = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(0.0, 0.0))
        for i in range(8):
            ox = 0.22 * i  # up to 1.54 m
            mx, my = true_open.apply_point([ox, 0.0])
            lat_i, lon_i, alt_i = enu_to_lla(mx, my, ORIGIN_LLA[2], ORIGIN_LLA)
            obs_i = parse_rtk_gngga_json(format_gngga(lat_i, lon_i, alt_i, fix_quality=5, hdop=1.0))
            eng_flt.observe_rtk(obs_i, odom_x=ox, odom_y=0.0, odom_yaw=0.0)
            if abs(ox - 0.88) < 1e-6:
                self.assertFalse(eng_flt.aligned, "RTK_FLOAT must require >=1.25m baseline before locking")
        self.assertTrue(eng_flt.aligned)

        # --- Mode 5: Indoor NO_FIX cold boot 0-motion relocalization via FAST-LIVO2 prior map ---
        eng_indoor = GnssSlamFusionEngine(ORIGIN_LLA, structural_matcher=matcher)
        indoor_scan = _raycast_2d_scan((-4.8, 2.2, 1.35), l_walls, range_max_m=18.0)
        indoor_pts = scan_ranges_to_base_points(indoor_scan["ranges"], max_range_m=15.0)
        res_m5 = eng_indoor.try_scan_relocalization_or_refine(indoor_pts, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
        self.assertIsNotNone(res_m5)
        self.assertTrue(res_m5.admitted, res_m5)
        self.assertTrue(eng_indoor.aligned)
        self.assertEqual(eng_indoor.reloc_method, "INDOOR_LIVO_MAP_LOCK")
        self.assertLess(math.hypot(eng_indoor.t_map_odom.tx - (-4.8), eng_indoor.t_map_odom.ty - 2.2), 0.15)
        self.assertLess(abs(wrap_angle(eng_indoor.t_map_odom.yaw - 1.35)), math.radians(2.5))

        # Symmetric endless parallel hallway must NOT false-lock under indoor NO_FIX 180-deg flip ambiguity
        sym_walls = [(-20.0, -1.5, 20.0, -1.5), (-20.0, 1.5, 20.0, 1.5)]
        sym_grid = _make_grid_from_segments((-20.0, -4.0, 20.0, 4.0), 0.15, sym_walls, frame="map")
        matcher_sym = StructuralScanMatcher(sym_grid, indoor_anchors=[[0.0, 0.0]])
        eng_sym = GnssSlamFusionEngine(ORIGIN_LLA, structural_matcher=matcher_sym)
        sym_scan = _raycast_2d_scan((0.0, 0.0, 0.2), sym_walls, range_max_m=18.0)
        sym_pts = scan_ranges_to_base_points(sym_scan["ranges"], max_range_m=15.0)
        sym_res = eng_sym.try_scan_relocalization_or_refine(sym_pts, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
        self.assertFalse(eng_sym.aligned, f"180-deg symmetric corridor must be rejected: {sym_res}")

    def test_ac1_ekf_multipath_gate_float_drift_and_fastlivo2_degeneration_fuser(self):
        # 1. EpochContinuousOdomFuser bridges a 2.5m open-field FAST-LIVO2 jump seamlessly
        fuser = EpochContinuousOdomFuser()
        prev_out = None
        max_step_jump = 0.0
        for step in range(25):
            t_s = 100.0 + step * 0.1
            true_x = step * 0.10
            fuser.ingest_wheel_imu(true_x, 0.0, 0.0, mono_s=t_s)
            # At step 12, FAST-LIVO2 degenerates in barren open field and jumps +2.5m in X & +0.6 rad in yaw!
            livo_x = true_x + (2.5 if step >= 12 else 0.0)
            livo_yaw = 0.60 if step == 12 else 0.0
            out = fuser.ingest_livo(livo_x, 0.0, livo_yaw, mono_s=t_s)
            if prev_out is not None:
                max_step_jump = max(max_step_jump, math.hypot(out["x"] - prev_out["x"], out["y"] - prev_out["y"]))
            prev_out = out
        self.assertGreaterEqual(fuser.degeneration_events, 1)
        self.assertLess(max_step_jump, 0.12, "Continuous odom fuser must absorb 2.5m FAST-LIVO2 jump without discontinuity")
        self.assertAlmostEqual(prev_out["x"], 2.40, delta=0.05)

        # 2. EKF tracks drifted open-field odom under RTK_FLOAT + slam_degraded and rejects 4.8m multipath spike
        eng = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(0.0, 0.0))
        ox = oy = 0.0
        odom_yaw_bias = 0.045
        true_x = true_y = 0.0
        for step in range(80):
            true_x = step * 0.60
            true_y = 4.0 * math.sin(step * 0.06)
            ox = (true_x * math.cos(odom_yaw_bias) - true_y * math.sin(odom_yaw_bias)) * 1.04
            oy = (true_x * math.sin(odom_yaw_bias) + true_y * math.cos(odom_yaw_bias)) * 1.04
            spike = 4.8 if step == 45 else 0.0
            lat, lon, alt = enu_to_lla(true_x + spike, true_y - spike * 0.5, ORIGIN_LLA[2], ORIGIN_LLA)
            is_float = step >= 20
            obs = parse_rtk_gngga_json(format_gngga(lat, lon, alt, fix_quality=5 if is_float else 4, hdop=0.9))
            eng.observe_rtk(obs, odom_x=ox, odom_y=oy, odom_yaw=odom_yaw_bias, slam_degraded=is_float)
            if step == 45:
                est_45 = eng.t_map_odom.apply_pose({"x": ox, "y": oy, "yaw": odom_yaw_bias})
                self.assertLess(math.hypot(est_45["x"] - true_x, est_45["y"] - true_y), 0.20)
        final_est = eng.t_map_odom.apply_pose({"x": ox, "y": oy, "yaw": odom_yaw_bias})
        raw_odom_err = math.hypot(ox - true_x, oy - true_y)
        fused_err = math.hypot(final_est["x"] - true_x, final_est["y"] - true_y)
        self.assertGreater(raw_odom_err, 2.0)
        self.assertLess(fused_err, 0.28)
        self.assertGreaterEqual(eng.outliers_rejected, 1)

    def test_ac2_stage1_to_stage2_manual_fastlivo2_gnss_hd_map_and_mapstore_tiles(self):
        cal = _build_stage1_calibration()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cal_path = write_active_calibration(root / "active_calibration.json", cal)

            # Enforce Stage 1 boundary: rear_mid360 must be rejected for HD mapping
            with self.assertRaisesRegex(ValueError, "sensor_not_slam_eligible_for_global_map"):
                compile_fastlivo2_gnss_hd_map(
                    poses_odom=[{"stamp_s": 1.0, "x": 0.0, "y": 0.0, "yaw": 0.0}, {"stamp_s": 2.0, "x": 2.0, "y": 0.0, "yaw": 0.0}],
                    gnss_samples=[],
                    calibration_record=cal,
                    points_livo_frame=[(0.0, 0.0, 0.0)] * 25,
                    source_sensor="rear_mid360",
                )

            # Simulate indoor lobby (NO_FIX, x in [-10..0]) + 150m outdoor loop (x in [0..130], y in [0..55])
            traj = []
            gnss = []
            cloud_livo = []
            drift_yaw = 0.038
            drift_scale = 1.032

            def to_drifted_livo(mx: float, my: float, myaw: float) -> tuple[float, float, float]:
                lx = (mx * math.cos(drift_yaw) - my * math.sin(drift_yaw)) * drift_scale
                ly = (mx * math.sin(drift_yaw) + my * math.cos(drift_yaw)) * drift_scale
                return lx, ly, wrap_angle(myaw + drift_yaw)

            true_waypoints = [
                (-8.0, 0.0), (0.0, 0.0), (65.0, 0.0), (130.0, 45.0),
                (65.0, 55.0), (0.0, 10.0), (0.0, 0.0),
            ]
            t_cursor = 1000.0
            for (ax, ay), (bx, by) in zip(true_waypoints, true_waypoints[1:]):
                seg_d = math.hypot(bx - ax, by - ay)
                yaw = math.atan2(by - ay, bx - ax)
                n_steps = max(4, int(math.ceil(seg_d / 2.0)))
                for k in range(n_steps):
                    frac = k / n_steps
                    mx = ax + (bx - ax) * frac
                    my = ay + (by - ay) * frac
                    lx, ly, lyaw = to_drifted_livo(mx, my, yaw)
                    t_cursor += 0.5
                    traj.append({"stamp_s": t_cursor, "x": lx, "y": ly, "z": 0.0, "yaw": lyaw})
                    for lat_off in (-1.0, -0.4, 0.0, 0.4, 1.0):
                        px = lx - math.sin(lyaw) * lat_off
                        py = ly + math.cos(lyaw) * lat_off
                        cloud_livo.append((px, py, 0.0, 125, 130, 135))
                    if mx <= 0.5:
                        for wall_y in (-3.2, 3.2):
                            wx, wy, _ = to_drifted_livo(mx, wall_y, 0.0)
                            cloud_livo.append((wx, wy, 0.85, 180, 180, 180))
                    if mx > 2.0:
                        ant_e = mx + math.cos(yaw) * (-0.08)
                        ant_n = my + math.sin(yaw) * (-0.08)
                        lat, lon, alt = enu_to_lla(ant_e, ant_n, ORIGIN_LLA[2], ORIGIN_LLA)
                        gnss.append({
                            "stamp_s": t_cursor,
                            "latitude": lat,
                            "longitude": lon,
                            "altitude": alt,
                            "fix_quality": 4,
                            "satellites": 20,
                            "hdop": 0.7,
                        })
            for wy in [i * 0.25 for i in range(-12, 13)]:
                wx_l, wy_l, _ = to_drifted_livo(-9.5, wy, 0.0)
                cloud_livo.append((wx_l, wy_l, 0.9, 180, 180, 180))

            pcd_path = root / "cloud.pcd"
            _write_ascii_pcd(pcd_path, cloud_livo)
            livo_lobby = to_drifted_livo(-6.0, 0.0, 0.0)
            livo_east = to_drifted_livo(130.0, 45.0, 0.0)
            pub_payload = build_manual_hd_publication_payload(
                poses_odom=traj,
                gnss_samples=gnss,
                calibration_record_or_path=cal_path,
                pcd_or_ply_path=pcd_path,
                source_sensor="front_mid360",
                waypoints=[
                    {"entity_id": "indoor.lobby", "name": "室内门厅", "environment": "indoor", "zone": "lobby", "odom_xy": [livo_lobby[0], livo_lobby[1]]},
                    {"entity_id": "outdoor.east_station", "name": "东侧外场桩点", "environment": "outdoor", "zone": "field", "odom_xy": [livo_east[0], livo_east[1]]},
                ],
                origin_lla=ORIGIN_LLA,
                map_id="sdd075-field-hd",
            )
            self.assertEqual(pub_payload["grid"]["frame"], "map")
            self.assertLess(pub_payload["rectification_summary"]["post_rectification_rms_m"], 0.08)
            self.assertGreaterEqual(len(pub_payload["walk_graph"]["nodes"]), 15)
            self.assertGreaterEqual(len(pub_payload["indoor_reloc_anchors"]), 1)

            # Publish into production MapStore HTTP server and verify dynamic 0.15m corridor subgrid!
            store = MapStore(root / "map_store")
            endpoints = {
                "/frontier": frontier,
                "/semantic": assess_semantics,
                "/resolve": resolve_place,
                "/route": route,
                "/corridor-review": review_corridor,
                "/topological-patrol": plan_topological_patrol,
                "/publish": store.publish,
                "/load": store.load,
                "/scene": store.scene,
            }
            with PreviewHTTP(("127.0.0.1", 0), endpoints, Handler) as httpd:
                port = httpd.server_address[1]
                t_srv = threading.Thread(target=httpd.serve_forever, daemon=True)
                t_srv.start()
                try:
                    pub_res = publish_hd_map_to_services(
                        pub_payload,
                        map_publish_url=f"http://127.0.0.1:{port}/publish",
                        survey_register_url=None,
                    )
                    self.assertEqual(pub_res["status"], "ok")
                    ref = pub_res["map_ref"]
                    loaded = store.load({
                        "map_id": ref["id"],
                        "revision": ref["revision"],
                        "corridor_bounds": [55.0, -6.0, 80.0, 8.0],
                        "locomotion_profile": "lingao_wheeled",
                        "include_reloc_anchors": True,
                    })
                    self.assertEqual(loaded["status"], "ok")
                    self.assertIn("corridor_grid", loaded)
                    self.assertAlmostEqual(loaded["corridor_grid"]["resolution"], 0.15, places=3)
                    self.assertIn("corridor_semantic_layers", loaded)
                    self.assertIsNotNone(loaded["indoor_reloc_grid"])
                finally:
                    httpd.shutdown()
                    t_srv.join(timeout=2.0)

    def test_ac3_survey_cold_boot_relocalizing_indoor_and_outdoor_plus_safety_blocks(self):
        walls = [
            (-10.0, -4.0, -10.0, 4.0),  # indoor west wall
            (-10.0, -4.0, -2.0, -4.0),  # indoor south wall
            (-10.0, 4.0, -2.0, 4.0),    # indoor north wall
            (-6.5, 0.8, -5.2, 0.8),     # indoor asymmetric pillar
            (-6.5, 0.8, -6.5, 2.2),
        ]
        cloud = []
        traj = []
        gnss = []
        pts_route = [(-8.0, 0.0), (0.0, 0.0), (22.0, 0.0), (42.0, -12.0), (18.0, 10.0), (0.0, 0.0)]
        ts = 500.0
        # Explicit simulated ground returns covering the test lanes. Sparse centerline
        # poses themselves provide no evidence of clearance at the landmark entrances.
        for cx,cy in pts_route:
            for ix in range(-20,21):
                for iy in range(-20,21):
                    if ix*ix+iy*iy <= 400:
                        cloud.append((cx+ix*.10,cy+iy*.10,0.))
        for (ax,ay),(bx,by) in zip(pts_route,pts_route[1:]):
            length=math.hypot(bx-ax,by-ay)
            ux,uy=(bx-ax)/length,(by-ay)/length
            for step in range(math.ceil(length/.10)+1):
                along=min(step*.10,length)
                for side in range(-20,21):
                    cloud.append((ax+along*ux-.10*side*uy,ay+along*uy+.10*side*ux,0.))
        for (ax, ay), (bx, by) in zip(pts_route, pts_route[1:]):
            d = math.hypot(bx - ax, by - ay)
            yaw = math.atan2(by - ay, bx - ax)
            n = max(3, int(math.ceil(d / 1.5)))
            for k in range(n):
                mx = ax + (bx - ax) * (k / n)
                my = ay + (by - ay) * (k / n)
                ts += 0.4
                traj.append({"stamp_s": ts, "x": mx, "y": my, "yaw": yaw})
                for off in (-1.2, -0.6, 0.0, 0.6, 1.2):
                    cloud.append((mx, my + off, 0.0))
                if mx > 1.0:
                    ant_e = mx + math.cos(yaw) * (-0.08)
                    ant_n = my + math.sin(yaw) * (-0.08)
                    lat, lon, alt = enu_to_lla(ant_e, ant_n, ORIGIN_LLA[2], ORIGIN_LLA)
                    gnss.append({
                        "stamp_s": ts, "latitude": lat, "longitude": lon, "altitude": alt,
                        "fix_quality": 4, "satellites": 20, "hdop": 0.7,
                    })
        for x1, y1, x2, y2 in walls:
            steps = max(4, int(math.ceil(math.hypot(x2 - x1, y2 - y1) / 0.12)))
            for k in range(steps + 1):
                cloud.append((x1 + (x2 - x1) * k / steps, y1 + (y2 - y1) * k / steps, 0.9))

        pub_payload = build_manual_hd_publication_payload(
            poses_odom=traj,
            gnss_samples=gnss,
            calibration_record_or_path=_build_stage1_calibration(),
            points_livo_frame=cloud,
            source_sensor="front_mid360",
            waypoints=[
                {"entity_id": "outdoor.beacon", "name": "外场信标点", "environment": "outdoor", "zone": "field", "map_xy": [18.0, 10.0]},
                {"entity_id": "indoor.dock", "name": "室内充电桩", "environment": "indoor", "zone": "lobby", "map_xy": [-7.0, -1.2]},
            ],
            origin_lla=ORIGIN_LLA,
            map_id="field-e2e-map",
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = MapStore(root / "maps")
            endpoints = {
                "/frontier": frontier,
                "/semantic": assess_semantics,
                "/resolve": resolve_place,
                "/route": route,
                "/corridor-review": review_corridor,
                "/topological-patrol": plan_topological_patrol,
                "/publish": store.publish,
                "/load": store.load,
                "/scene": store.scene,
            }
            with PreviewHTTP(("127.0.0.1", 0), endpoints, Handler) as httpd:
                port = httpd.server_address[1]
                t_srv2 = threading.Thread(target=httpd.serve_forever, daemon=True)
                t_srv2.start()

                reg_dir = root / "runtime"
                reg_dir.mkdir()
                def bind_local_providers(survey_inst: Survey):
                    survey_inst.rover.map_ref = pub["map_ref"]
                    def _local_svc(row, name, body):
                        row.setdefault("bindings", {})[name] = {"plugin_id": name, "version": "1", "binding": "b" * 64}
                        if name == FRONTIER:
                            return frontier(body)
                        if name == SEMANTIC:
                            return assess_semantics(body)
                        if name == PUBLISH:
                            return store.publish(body)
                        if name == LOAD:
                            return store.load(body)
                        if name == RESOLVE:
                            return resolve_place(body)
                        if name == ROUTE:
                            return route(body)
                        if name == CORRIDOR:
                            return review_corridor(body)
                        if name == TOPOLOGY_PATROL:
                            return plan_topological_patrol(body)
                        raise AssertionError(f"unexpected service {name}")

                    survey_inst.service = _local_svc
                    return survey_inst

                agent_tasks: dict[str, dict] = {}

                class _AgentStub(BaseHTTPRequestHandler):
                    def do_GET(self):
                        if self.path.startswith("/agent/tasks?"):
                            tid = self.path.split("id=")[1].split("&")[0]
                            raw = json.dumps(agent_tasks.get(tid, {})).encode("utf-8")
                        else:
                            raw = b"{}"
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)

                    def do_POST(self):
                        length = int(self.headers.get("Content-Length", "0"))
                        _ = self.rfile.read(length)
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"status":"ok"}')

                    def log_message(self, *args):
                        return

                agent_httpd = ThreadingHTTPServer(("127.0.0.1", 0), _AgentStub)
                agent_port = agent_httpd.server_address[1]
                threading.Thread(target=agent_httpd.serve_forever, daemon=True).start()
                try:
                    pub = publish_hd_map_to_services(
                        pub_payload,
                        map_publish_url=f"http://127.0.0.1:{port}/publish",
                        survey_register_url=None,
                    )
                    cfg = {
                        "environment": "hardware",
                        "robot_id": "lingao-orin-nx",
                        "calibration_id": "cal.sdd075.stage1",
                        "radius": 0.28,
                        "clearance_margin_m": 0.15,
                        "max_step": 1.20,
                        "execution_mode": "continuous_path",
                        "observed_prefix": True,
                        "allow_live_window": True,
                        "corridor_graph": True,
                        "require_global_alignment": True,
                        "auto_relocalize_on_boot": True,
                        "locomotion_profile": "lingao_wheeled",
                        "max_goals": 45,
                        "max_refocus": 1,
                        "timeout_s": 300,
                        "navigation_map_id": "field-e2e-map",
                        "enu_origin": list(ORIGIN_LLA),
                        "area": {"aliases": ["外场测试区"], "bounds": [-20.0, -25.0, 55.0, 25.0]},
                        "annotations": [],
                    }

                    def start_task(survey_inst: Survey, task_id: str, kind: str, tool: str, args: dict, version: str):
                        op_id = f"{task_id}/step/1"
                        agent_tasks[task_id] = {
                            "id": task_id,
                            "text": f"test {task_id}",
                            "state": "RUNNING",
                            "provider": "skill/test",
                            "steps": [{"operation_id": op_id, "tool": tool, "args": args, "version": version}],
                        }
                        return survey_inst.poll(kind, {
                            "operation_id": op_id,
                            "arguments": args,
                            "version": version,
                            "trace": {"task_id": task_id, "parent_event_id": f"ev-{task_id}"},
                        })

                    # Case A: Barren open-field cold boot at (41.0, -11.5, yaw=2.4 rad), odom=(0,0,0)!
                    eng_a = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(-0.08, 0.0))
                    rover_a = _SimHardwareRover(true_pose_map=[41.0, -11.5, 2.40], engine=eng_a, walls=walls)
                    survey_a = bind_local_providers(Survey(rover_a, dict(cfg), str(root / "s_a.json"), reg_dir, f"http://127.0.0.1:{agent_port}"))
                    survey_a.register_hd_map({"map_ref": pub["map_ref"], "promote": True})
                    self.assertFalse(eng_a.aligned, "Cold boot starts unaligned in barren open field")

                    start_task(survey_a, "nav-open-cold", "navigate", "navigate_survey_place", {"place": "外场信标点"}, "6.1")
                    for _ in range(50):
                        row_cur = survey_a.rows["nav-open-cold"]
                        if row_cur["status"] in ("SUCCEEDED", "BLOCKED", "FAILED", "RECOVERY_REQUIRED"):
                            break
                        survey_a.advance(row_cur)

                    row_a = survey_a.rows["nav-open-cold"]
                    self.assertEqual(row_a["status"], "SUCCEEDED", row_a.get("reason"))
                    self.assertEqual(row_a["relocalization_receipt"]["method"], "GNSS_ACTIVE_SHORT_BASELINE")
                    self.assertLessEqual(row_a["reloc_distance_m"], 1.35)
                    self.assertLess(math.hypot(rover_a.true_x - 18.0, rover_a.true_y - 10.0), 0.15)

                    # Case B: Indoor NO_FIX cold boot at (-7.5, -1.0, yaw=0.45 rad), odom=(0,0,0) -> 0.00m instant lock!
                    eng_b = GnssSlamFusionEngine(ORIGIN_LLA, lever_arm_xy=(-0.08, 0.0))
                    rover_b = _SimHardwareRover(true_pose_map=[-7.5, -1.0, 0.45], engine=eng_b, walls=walls, gnss_enabled=False)
                    survey_b = bind_local_providers(Survey(rover_b, dict(cfg), str(root / "s_b.json"), reg_dir, f"http://127.0.0.1:{agent_port}"))
                    survey_b.register_hd_map({"map_ref": pub["map_ref"], "promote": True})
                    start_task(survey_b, "reloc-indoor-cold", "relocalize", "relocalize_outdoor_pose", {"mode": "indoor_prior"}, "1")
                    for _ in range(5):
                        if survey_b.rows["reloc-indoor-cold"]["status"] != "RUNNING":
                            break
                        survey_b.advance(survey_b.rows["reloc-indoor-cold"])
                    row_b = survey_b.rows["reloc-indoor-cold"]
                    self.assertEqual(row_b["status"], "SUCCEEDED", row_b.get("reason"))
                    self.assertEqual(len(rover_b.dispatched_ops), 0, "Indoor structural relocalization requires 0.00m motion")
                    self.assertEqual(row_b["relocalization_receipt"]["method"], "INDOOR_LIVO_MAP_LOCK")

                    # Case C1: Safety block when NO_FIX in barren open field -> 0 motion!
                    eng_c1 = GnssSlamFusionEngine(ORIGIN_LLA)
                    rover_c1 = _SimHardwareRover(true_pose_map=[35.0, 0.0, 0.0], engine=eng_c1, walls=walls, gnss_enabled=False)
                    survey_c1 = bind_local_providers(Survey(rover_c1, dict(cfg), str(root / "s_c1.json"), reg_dir, f"http://127.0.0.1:{agent_port}"))
                    survey_c1.register_hd_map({"map_ref": pub["map_ref"], "promote": True})
                    start_task(survey_c1, "nav-nofix-open", "navigate", "navigate_survey_place", {"place": "外场信标点"}, "6")
                    for _ in range(5):
                        if survey_c1.rows["nav-nofix-open"]["status"] != "RUNNING":
                            break
                        survey_c1.advance(survey_c1.rows["nav-nofix-open"])
                    self.assertEqual(survey_c1.rows["nav-nofix-open"]["status"], "BLOCKED")
                    self.assertEqual(survey_c1.rows["nav-nofix-open"]["diagnosis_override"]["boundary_kind"], "gnss_signal_unavailable")
                    self.assertEqual(len(rover_c1.dispatched_ops), 0)

                    # Case C2: Safety block when single-antenna GPS cold boot is boxed in <0.85m on all sides -> 0 motion!
                    box_walls = [
                        (29.4, -0.6, 30.6, -0.6), (30.6, -0.6, 30.6, 0.6),
                        (30.6, 0.6, 29.4, 0.6), (29.4, 0.6, 29.4, -0.6),
                    ]
                    eng_c2 = GnssSlamFusionEngine(ORIGIN_LLA)
                    rover_c2 = _SimHardwareRover(true_pose_map=[30.0, 0.0, 0.0], engine=eng_c2, walls=box_walls)
                    survey_c2 = bind_local_providers(Survey(rover_c2, dict(cfg), str(root / "s_c2.json"), reg_dir, f"http://127.0.0.1:{agent_port}"))
                    survey_c2.register_hd_map({"map_ref": pub["map_ref"], "promote": True})
                    start_task(survey_c2, "nav-boxed", "navigate", "navigate_survey_place", {"place": "外场信标点"}, "6")
                    for _ in range(3):
                        if survey_c2.rows["nav-boxed"]["status"] != "RUNNING":
                            break
                        survey_c2.advance(survey_c2.rows["nav-boxed"])
                    self.assertEqual(survey_c2.rows["nav-boxed"]["status"], "BLOCKED")
                    self.assertEqual(
                        survey_c2.rows["nav-boxed"]["diagnosis_override"]["boundary_kind"],
                        "relocalization_clearance_insufficient",
                    )
                    self.assertEqual(len(rover_c2.dispatched_ops), 0)
                finally:
                    agent_httpd.shutdown()
                    agent_httpd.server_close()
                    httpd.shutdown()
                    t_srv2.join(timeout=2.0)

    def test_ac4_orin_nx_docker_resource_caps_and_fast_scan_matcher_latency(self):
        import re

        # 1. Verify compose/hardware-autonomy.yaml enforces explicit Orin NX CPU, RAM (no swap thrash), and PID caps
        hw_yaml = (Path(__file__).resolve().parents[1] / "compose" / "hardware-autonomy.yaml").read_text(encoding="utf-8")
        expected_services = (
            "core", "gateway", "edge-adapter-wheeled", "perception", "slam-gnss-bridge",
            "ros-graph-probe", "survey-providers", "survey-session", "agent", "console",
        )
        cpus = [float(x) for x in re.findall(r'cpus:\s*"([0-9.]+)"', hw_yaml)]
        mems = [int(x) for x in re.findall(r"mem_limit:\s*(\d+)m", hw_yaml)]
        swaps = [int(x) for x in re.findall(r"memswap_limit:\s*(\d+)m", hw_yaml)]
        pids = [int(x) for x in re.findall(r"pids_limit:\s*(\d+)", hw_yaml)]
        self.assertEqual(len(cpus), len(expected_services))
        self.assertEqual(len(mems), len(expected_services))
        self.assertEqual(mems, swaps, "memswap_limit must equal mem_limit on Jetson Orin NX to forbid NVMe swap thrash")
        self.assertEqual(len(pids), len(expected_services))
        self.assertLessEqual(sum(cpus), 3.80, "Autonomy Docker stack must leave >=4.2 of 8 Orin NX cores for FAST-LIVO2 + drivers")
        self.assertLessEqual(sum(mems), 2560, "Autonomy Docker stack must stay <=2.5 GB out of 16 GB Orin NX unified LPDDR5")
        self.assertIn('OMP_NUM_THREADS: "1"', hw_yaml)

        # 2. Verify integer-offset StructuralScanMatcher 360-deg global indoor cold-boot latency stays < 25ms
        l_walls = [
            (-10.0, -4.0, 2.0, -4.0),
            (-10.0, -4.0, -10.0, 4.5),
            (-10.0, 4.5, -1.5, 4.5),
            (-5.5, 1.2, -4.0, 1.2),
            (-5.5, 1.2, -5.5, 2.6),
        ]
        grid = _make_grid_from_segments((-12.0, -6.0, 6.0, 6.0), 0.15, l_walls, frame="map")
        matcher = StructuralScanMatcher(grid, indoor_anchors=[[-7.0, 0.0], [-4.0, -1.5], [-2.0, 1.5]])
        scan = _raycast_2d_scan((-6.8, -0.9, 0.42), l_walls, range_max_m=16.0)
        pts = scan_ranges_to_base_points(scan["ranges"], max_range_m=15.0)
        res = matcher.match(pts, centers_xy=matcher.indoor_anchors, search_radius_m=3.2, min_inlier_ratio=0.58, min_peak_ratio=1.30)
        self.assertTrue(res.admitted, res)
        self.assertLess(res.elapsed_ms, 30.0, f"Scan match took {res.elapsed_ms}ms, risking 50Hz odom jitter on Orin NX")


if __name__ == "__main__":
    unittest.main()
