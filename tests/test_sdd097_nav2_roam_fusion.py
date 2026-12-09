"""SDD-097 acceptance & contract tests: Phase 1 Nav2/ROAM read-only fusion + Ackermann validation."""
from __future__ import annotations

import ast
import http.client
import json
import math
from pathlib import Path
import threading
import unittest

from edge_contracts.nav2_planner import (
    BUILTIN_VEHICLE_PROFILES,
    NAV2_BACKEND_ID,
    NAV2_COST_LETHAL,
    ROAM_BACKEND_ID,
    build_nav2_costmap_2d,
    canonical_map_digest,
    check_planner_capability,
    validate_candidate_path,
    validate_planner_request_context,
    validate_vehicle_profile,
)
from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES, validate_semantic_layers
from exploration.survey_route import route
from exploration.survey_session import Survey
from navigation.ackermann_planner import plan_ackermann_se2, simulate_ackermann_bicycle
from ros_adapter.contract import load_embodiment_manifest
from ros_adapter.nav2_readonly_bridge import (
    BridgeHandler,
    costmap_lethal_fingerprint,
    expected_lethal_fingerprint_from_costmap,
    nav2_cost_to_occ_value,
    quaternion_to_yaw,
    yaw_to_quaternion,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_grid(w: int, h: int, res: float = 0.2, ox: float = 0.0, oy: float = 0.0, frame: str = "map", fill: int = 0):
    return {
        "frame": frame,
        "resolution": res,
        "width": w,
        "height": h,
        "origin": [ox, oy, 0.0],
        "cells": [fill] * (w * h),
    }


def _fill_rect(grid: dict, x0: float, y0: float, x1: float, y1: float, val: int = 100):
    res = grid["resolution"]
    ox, oy = grid["origin"][0], grid["origin"][1]
    w, h = grid["width"], grid["height"]
    for gy in range(h):
        wy = oy + (gy + 0.5) * res
        if not (y0 <= wy <= y1):
            continue
        for gx in range(w):
            wx = ox + (gx + 0.5) * res
            if x0 <= wx <= x1:
                grid["cells"][gy * w + gx] = val


def _fresh_loc(frame: str = "map", stamp_ns: int = 10_000_000_000):
    return {
        "frame": frame,
        "stamp_ns": stamp_ns,
        "epoch": "loc-epoch-1",
        "transform_source": "map_odom_tf",
        "fresh": True,
    }


def _map_ref(grid: dict, map_id: str = "site_test", revision: str = "rev-1"):
    ref = {"id": map_id, "revision": revision, "frame": grid["frame"]}
    ref["digest"] = canonical_map_digest(grid, map_id=map_id, map_revision=revision)
    return ref


def _base_request(grid: dict, start: list[float], goal: list[float], *, live: dict | None = None, **extra):
    res = grid["resolution"]
    ox, oy = grid["origin"][0], grid["origin"][1]
    bounds = [ox, oy, ox + grid["width"] * res, oy + grid["height"] * res]
    req = {
        "published_grid": grid,
        "live_grid": live if live is not None else grid,
        "pose": start[:2],
        "goal": goal[:2],
        "bounds": bounds,
        "footprint_radius": 0.28,
        "clearance_margin_m": 0.10,
        "max_step": 0.80,
        "avoid": [],
        "execution_mode": "continuous_path",
        "rejected": [],
    }
    req.update(extra)
    return req


class TestAC1DefaultLingaoRoamUnchanged(unittest.TestCase):
    def test_legacy_route_contract_preserved_with_zero_nav2_side_effects(self):
        grid = _make_grid(40, 20, res=0.2)
        req = _base_request(grid, [1.0, 2.0], [6.0, 2.0])
        res = route(req)
        self.assertEqual(res["state"], "WAYPOINT")
        self.assertIn("through_points", res)
        self.assertIn("route_curve", res)
        self.assertNotIn("planner_receipt", res)

    def test_sdd058_route_manifests_bumped_and_aligned(self):
        hw = json.loads((ROOT / "capabilities/hardware-autonomy/runtime/sdd058.route.json").read_text("utf-8"))
        camp = json.loads((ROOT / "scene/campus_large/navigation/runtime/sdd058.route.json").read_text("utf-8"))
        self.assertEqual(hw["version"], "1.8.0")
        self.assertEqual(camp["version"], "1.8.0")
        self.assertIn("planning.survey_route", hw["provides"])
        self.assertIn("planning.survey_route", camp["provides"])

    def test_nav2_compose_profile_is_optional_and_strictly_readonly(self):
        compose_text = (ROOT / "compose/nav2-planner-readonly.yaml").read_text("utf-8")
        yaml_body = "\n".join(
            line for line in (ROOT / "capabilities/nav2-planner/config/nav2_readonly_planner.yaml").read_text("utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        self.assertIn('profiles: ["nav2-readonly"]', compose_text)
        for forbidden in ("controller_server", "bt_navigator", "behavior_server", "velocity_smoother", "/cmd_vel", "/edge/submit_path"):
            self.assertNotIn(forbidden, yaml_body)
        self.assertIn("nav2_planner", compose_text)
        self.assertIn("nav2_readonly_bridge", compose_text)


class TestAC2Nav2ReadOnlyBoundary(unittest.TestCase):
    def test_bridge_and_contract_have_zero_top_level_rclpy(self):
        for rel in ("edge_contracts/nav2_planner.py", "navigation/ackermann_planner.py", "ros_adapter/nav2_readonly_bridge.py"):
            tree = ast.parse((ROOT / rel).read_text("utf-8"), filename=rel)
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name.split(".")[0], "rclpy", rel)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotEqual(node.module.split(".")[0], "rclpy", rel)

    def test_occ_mapping_and_lethal_fingerprint_roundtrip(self):
        self.assertEqual(nav2_cost_to_occ_value(0), 0)
        self.assertEqual(nav2_cost_to_occ_value(254), 100)
        self.assertEqual(nav2_cost_to_occ_value(255), -1)
        for soft in (1, 50, 120, 220):
            occ = nav2_cost_to_occ_value(soft)
            self.assertGreaterEqual(occ, 1)
            self.assertLess(occ, 99)

        grid = _make_grid(20, 20, res=0.2)
        _fill_rect(grid, 1.6, 1.6, 2.4, 2.4, 100)
        cm = build_nav2_costmap_2d(grid, grid, [0.0, 0.0, 4.0, 4.0], 0.28, [])
        fp_expected = expected_lethal_fingerprint_from_costmap(cm)
        occ_data = [nav2_cost_to_occ_value(v) for v in cm["data"]]
        lethal_mask = bytes(1 if v >= 99 else 0 for v in occ_data)
        fp_actual = costmap_lethal_fingerprint(
            frame=cm["frame"],
            width=cm["width"],
            height=cm["height"],
            resolution=cm["resolution"],
            origin=cm["origin"][:2],
            lethal_mask=lethal_mask,
        )
        self.assertEqual(fp_actual, fp_expected)
        # Mutating one lethal cell breaks fingerprint immediately
        flipped = bytearray(lethal_mask)
        flipped[0] = 1 - flipped[0]
        fp_mutated = costmap_lethal_fingerprint(
            frame=cm["frame"],
            width=cm["width"],
            height=cm["height"],
            resolution=cm["resolution"],
            origin=cm["origin"][:2],
            lethal_mask=bytes(flipped),
        )
        self.assertNotEqual(fp_mutated, fp_expected)

    def test_quaternion_yaw_roundtrip(self):
        for ang in (-math.pi + 0.01, -1.5, -0.3, 0.0, 0.75, 2.4, math.pi - 0.01):
            q = yaw_to_quaternion(ang)
            back = quaternion_to_yaw(*q)
            self.assertAlmostEqual(math.sin(back - ang), 0.0, places=6)
            self.assertAlmostEqual(math.cos(back - ang), 1.0, places=6)

    def test_bridge_http_handler_readonly_surface(self):
        from http.server import ThreadingHTTPServer

        class _StubBridge:
            def health(self):
                return {"status": "ok", "ready": True, "read_only": True, "backend_id": NAV2_BACKEND_ID}

            def plan(self, body):
                return {"ok": False, "error_code": "planner.kinematics_unsupported", "backend_id": NAV2_BACKEND_ID}

        server = ThreadingHTTPServer(("127.0.0.1", 0), BridgeHandler)
        server.node = _StubBridge()
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("GET", "/health")
            r = conn.getresponse()
            body = json.loads(r.read().decode("utf-8"))
            self.assertEqual(r.status, 200)
            self.assertTrue(body["read_only"])
            conn.request("POST", "/plan", body=json.dumps({"planner_id": "NavfnPlanner"}), headers={"Content-Type": "application/json"})
            r2 = conn.getresponse()
            body2 = json.loads(r2.read().decode("utf-8"))
            self.assertEqual(r2.status, 200)
            self.assertEqual(body2["error_code"], "planner.kinematics_unsupported")
            conn.close()
        finally:
            server.shutdown()
            server.server_close()


class TestAC3MapDigestCostmapAndAdmission(unittest.TestCase):
    def test_hard_constraints_mapped_to_lethal_and_soft_preferences_never_override(self):
        grid = _make_grid(30, 20, res=0.2)
        n = 30 * 20
        steppable = [1.0] * n
        preferred = [0.2] * n
        risk = [0.0] * n
        # Put stairs strip (steppable=0.05) across middle y=[0..2.0], x=[2.8..3.4], EVEN WITH max preferred=1.0!
        for gy in range(20):
            wy = (gy + 0.5) * 0.2
            for gx in range(30):
                wx = (gx + 0.5) * 0.2
                idx = gy * 30 + gx
                if 2.8 <= wx <= 3.4 and wy <= 2.0:
                    steppable[idx] = 0.05
                    preferred[idx] = 1.0  # high preference must NOT override unsteppable hard veto!
                elif wy > 2.4:
                    preferred[idx] = 0.95  # preferred ramp corridor
                else:
                    risk[idx] = 0.35
        sem_payload = {
            "traversable": [1.0] * n,
            "risk": risk,
            "preferred": preferred,
            "steppable": steppable,
            "stamp_ns": 10_000_000_000,
            "valid_until_ns": 70_000_000_000,
            "source_ref": "a" * 64,
            "min_steppable": 0.75,
        }
        avoid = [{"center": [1.6, 1.0], "radius": 0.45}]
        sem = validate_semantic_layers(sem_payload, n, now_ns=10_000_000_000)
        cm = build_nav2_costmap_2d(
            grid, grid, [0.0, 0.0, 6.0, 4.0], 0.28, avoid, semantic=sem,
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["lingao_wheeled"],
        )
        # Verify stairs cell & avoid center cell are LETHAL (254)
        stairs_idx = int(1.0 / 0.2) * 30 + int(3.1 / 0.2)
        avoid_idx = int(1.0 / 0.2) * 30 + int(1.6 / 0.2)
        ramp_idx = int(3.0 / 0.2) * 30 + int(3.1 / 0.2)
        risk_idx = int(1.0 / 0.2) * 30 + int(4.6 / 0.2)
        self.assertEqual(cm["data"][stairs_idx], NAV2_COST_LETHAL)
        self.assertEqual(cm["data"][avoid_idx], NAV2_COST_LETHAL)
        # Soft preference cells must be strictly < 253
        self.assertLess(cm["data"][ramp_idx], 253)
        self.assertLess(cm["data"][risk_idx], 253)
        # Higher risk cell should have strictly higher soft cost than preferred ramp cell
        self.assertGreater(cm["data"][risk_idx], cm["data"][ramp_idx])

    def test_loaded_map_digest_mismatch_rejected_even_with_matching_frame_and_revision(self):
        grid = _make_grid(30, 20, res=0.2)
        ref = _map_ref(grid)

        def _fake_nav2_wrong_digest(payload):
            return {
                "ok": True,
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": "nav2-test",
                "frame": "map",
                "loaded_map_digest": "0" * 64,  # stale/different loaded map content!
                "loaded_costmap_digest": payload["costmap_2d"]["costmap_digest"],
                "native_poses": [[1.0, 2.0, 0.0], [3.0, 2.0, 0.0], [5.0, 2.0, 0.0]],
            }

        req = _base_request(
            grid, [1.0, 2.0], [5.0, 2.0],
            planner_backend="nav2",
            planner_id="NavfnPlanner",
            map_ref=ref,
            localization=_fresh_loc(),
            allow_roam_fallback=True,  # MUST NOT silently fallback on map digest mismatch!
            _nav2_client=_fake_nav2_wrong_digest,
        )
        res = route(req)
        self.assertEqual(res["state"], "PARTIAL")
        self.assertEqual(res["reason"], "planner.map_digest_mismatch")
        self.assertFalse(res["planner_receipt"]["fallback_used"])

    def test_stale_localization_wrong_frame_and_keepout_violation_rejected(self):
        grid = _make_grid(30, 20, res=0.2)
        ref = _map_ref(grid)
        # 1. Stale localization
        bad_loc = _fresh_loc()
        bad_loc["fresh"] = False
        r1 = route(_base_request(grid, [1.0, 2.0], [5.0, 2.0], planner_backend="nav2", map_ref=ref, localization=bad_loc, allow_roam_fallback=True))
        self.assertEqual(r1["state"], "PARTIAL")
        self.assertEqual(r1["reason"], "planner.localization_stale")
        self.assertFalse(r1["planner_receipt"]["fallback_used"])

        # 2. Wrong frame
        wrong_loc = _fresh_loc(frame="odom")
        r2 = route(_base_request(grid, [1.0, 2.0], [5.0, 2.0], planner_backend="nav2", map_ref=ref, localization=wrong_loc, allow_roam_fallback=True))
        self.assertEqual(r2["state"], "PARTIAL")
        self.assertEqual(r2["reason"], "planner.frame_mismatch")

        # 3. Nav2 candidate crossing keepout zone -> rejected by Survey independent verifier
        avoid = [{"center": [3.0, 2.0], "radius": 0.6}]

        def _rogue_nav2(payload):
            return {
                "ok": True,
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": "nav2-rogue",
                "frame": "map",
                "loaded_map_digest": payload["costmap_2d"]["map_digest"],
                "loaded_costmap_digest": payload["costmap_2d"]["costmap_digest"],
                "native_poses": [[1.0 + 0.25 * i, 2.0, 0.0] for i in range(17)],
            }

        r3 = route(_base_request(
            grid, [1.0, 2.0], [5.0, 2.0], avoid=avoid,
            planner_backend="nav2", map_ref=ref, localization=_fresh_loc(),
            allow_roam_fallback=False, _nav2_client=_rogue_nav2,
        ))
        self.assertEqual(r3["state"], "PARTIAL")
        self.assertEqual(r3["reason"], "path.keepout_violation")
        self.assertEqual(len(r3["planner_receipt"]["native_poses"]), 17)

    def test_observed_prefix_keeps_global_candidate_separate_from_live_prefix(self):
        pub = _make_grid(40, 20, res=0.2)
        live = _make_grid(40, 20, res=0.2, fill=-1)
        # Only left half [0..4.0] is positively observed free in live grid
        _fill_rect(live, 0.0, 0.0, 4.0, 4.0, 0)
        ref = _map_ref(pub)

        def _clean_nav2(payload):
            poses = [[1.0 + 0.2 * i, 2.0, 0.0] for i in range(31)]  # x=1.0 -> 7.0
            return {
                "ok": True,
                "backend_id": NAV2_BACKEND_ID,
                "backend_version": "nav2-sim",
                "frame": "map",
                "loaded_map_digest": payload["costmap_2d"]["map_digest"],
                "loaded_costmap_digest": payload["costmap_2d"]["costmap_digest"],
                "native_poses": poses,
            }

        res = route(_base_request(
            pub, [1.0, 2.0], [7.0, 2.0], live=live, observed_prefix=True,
            planner_backend="nav2", map_ref=ref, localization=_fresh_loc(),
            _nav2_client=_clean_nav2,
        ))
        self.assertEqual(res["state"], "WAYPOINT")
        self.assertGreater(res["global_path"][-1][0], 6.5)
        # Dispatched prefix MUST stay strictly within observed region (< 4.0 - radius)
        self.assertLessEqual(res["through_points"][-1][0], 3.85)
        self.assertGreater(len(res["global_path"]), len(res["through_points"]))


class TestAC5OutageFallbackAndRollback(unittest.TestCase):
    def test_nav2_timeout_and_controlled_roam_fallback_only_before_motion(self):
        grid = _make_grid(30, 20, res=0.2)
        ref = _map_ref(grid)

        def _timeout_client(_payload):
            return {"ok": False, "error_code": "planner.backend_timeout", "backend_id": NAV2_BACKEND_ID}

        # 1. No fallback -> preserves timeout error
        r_no_fb = route(_base_request(
            grid, [1.0, 2.0], [5.0, 2.0],
            planner_backend="nav2", map_ref=ref, localization=_fresh_loc(),
            allow_roam_fallback=False, motion_started=False, _nav2_client=_timeout_client,
        ))
        self.assertEqual(r_no_fb["state"], "PARTIAL")
        self.assertEqual(r_no_fb["reason"], "planner.backend_timeout")
        self.assertFalse(r_no_fb["planner_receipt"]["fallback_used"])

        # 2. Fallback allowed before motion -> ROAM succeeds, preserves failure cause
        r_fb = route(_base_request(
            grid, [1.0, 2.0], [5.0, 2.0],
            planner_backend="nav2", map_ref=ref, localization=_fresh_loc(),
            allow_roam_fallback=True, motion_started=False, _nav2_client=_timeout_client,
        ))
        self.assertEqual(r_fb["state"], "WAYPOINT")
        rec = r_fb["planner_receipt"]
        self.assertEqual(rec["backend_id"], ROAM_BACKEND_ID)
        self.assertTrue(rec["fallback_used"])
        self.assertEqual(rec["fallback_from"], NAV2_BACKEND_ID)
        self.assertEqual(rec["backend_error_code"], "planner.backend_timeout")

        # 3. Motion already started -> MUST NOT silently fallback
        r_in_flight = route(_base_request(
            grid, [1.0, 2.0], [5.0, 2.0],
            planner_backend="nav2", map_ref=ref, localization=_fresh_loc(),
            allow_roam_fallback=True, motion_started=True, _nav2_client=_timeout_client,
        ))
        self.assertEqual(r_in_flight["state"], "PARTIAL")
        self.assertEqual(r_in_flight["reason"], "planner.backend_timeout")
        self.assertFalse(r_in_flight["planner_receipt"]["fallback_used"])


class TestAC6AckermannSecondChassisHeterogeneous(unittest.TestCase):
    def test_ackermann_manifest_and_capability_gating(self):
        manifest = load_embodiment_manifest(ROOT / "ros_adapter/manifests/ackermann_ugv_wheeled.json")
        self.assertEqual(manifest["embodiment_id"], "ackermann.ugv.wheeled")
        self.assertEqual(manifest["morphology"], "wheeled_ackermann")
        kc = manifest["kinematics_constraints"]
        self.assertAlmostEqual(kc["min_turning_radius_m"], 1.15)
        self.assertFalse(kc["can_rotate_in_place"])
        self.assertFalse(kc["allow_reverse"])
        self.assertTrue(kc["require_goal_yaw"])
        self.assertIn("ackermann_wheeled", LOCOMOTION_PROFILES)

        prof = validate_vehicle_profile("ackermann_wheeled")
        ok_navfn, err_navfn = check_planner_capability("NavfnPlanner", prof)
        self.assertFalse(ok_navfn)
        self.assertEqual(err_navfn, "planner.kinematics_unsupported")
        ok_smac, err_smac = check_planner_capability("SmacPlannerHybrid", prof)
        self.assertTrue(ok_smac)
        self.assertIsNone(err_smac)

    def test_group_a_both_reachable_ackermann_follows_turning_radius_arc(self):
        grid = _make_grid(60, 50, res=0.2)  # 12m x 10m open yard
        ref = _map_ref(grid, map_id="yard_a", revision="rev-a1")
        start = [1.5, 2.0, 0.0]
        goal = [7.5, 6.5, math.pi / 2.0]  # requires left turn + north entry yaw

        res_lingao = route(_base_request(
            grid, start, goal, start_pose=start, goal_pose=goal,
            vehicle_profile="lingao_wheeled", map_ref=ref, localization=_fresh_loc(),
        ))
        res_ack = route(_base_request(
            grid, start, goal, start_pose=start, goal_pose=goal,
            vehicle_profile="ackermann_wheeled", map_ref=ref, localization=_fresh_loc(),
        ))
        self.assertEqual(res_lingao["state"], "WAYPOINT")
        self.assertEqual(res_ack["state"], "WAYPOINT")
        ack_poses = res_ack["native_poses"]
        val = res_ack["planner_receipt"]["validation"]
        self.assertTrue(val["admitted"])
        self.assertTrue(val["kinematically_feasible"])
        self.assertFalse(val["has_in_place_rotation"])
        self.assertFalse(val["has_reverse_motion"])
        self.assertGreaterEqual(val["min_turning_radius_m"], 1.15 * 0.90)

        sim = simulate_ackermann_bicycle(
            ack_poses,
            published_grid=grid,
            live_grid=grid,
            bounds=[0.0, 0.0, 12.0, 10.0],
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["ackermann_wheeled"],
            start_pose=start,
            goal_pose=goal,
        )
        self.assertTrue(sim["reached"], sim)
        self.assertEqual(sim["reverse_steps"], 0)
        self.assertEqual(sim["in_place_rotation_steps"], 0)
        self.assertFalse(sim["physical_execution_signed_off"])

    def test_group_b_tight_corner_lingao_passes_ackermann_detours_or_blocks(self):
        # B1: Tight 90-degree lower corner dogleg + wide upper bypass corridor (y in [6.2..10.4])
        grid_b1 = _make_grid(75, 55, res=0.2)  # 15m x 11m
        # Outer walls
        _fill_rect(grid_b1, 0.0, 0.0, 15.0, 0.4, 100)
        _fill_rect(grid_b1, 0.0, 10.6, 15.0, 11.0, 100)
        _fill_rect(grid_b1, 0.0, 0.0, 0.4, 11.0, 100)
        _fill_rect(grid_b1, 14.6, 0.0, 15.0, 11.0, 100)
        # Central block + tight lower 90-deg dogleg
        _fill_rect(grid_b1, 5.0, 3.0, 9.6, 6.2, 100)
        _fill_rect(grid_b1, 5.0, 0.4, 6.0, 1.6, 100)
        _fill_rect(grid_b1, 7.4, 1.8, 9.6, 3.0, 100)
        start = [2.0, 2.3, 0.0]
        goal = [12.4, 2.3, 0.0]
        ref_b1 = _map_ref(grid_b1, map_id="site_b1", revision="rev-b1")
        r_lingao = route(_base_request(
            grid_b1, start, goal, start_pose=start, goal_pose=goal,
            vehicle_profile="lingao_wheeled", map_ref=ref_b1, localization=_fresh_loc(),
        ))
        r_ack = route(_base_request(
            grid_b1, start, goal, start_pose=start, goal_pose=goal,
            vehicle_profile="ackermann_wheeled", map_ref=ref_b1, localization=_fresh_loc(),
        ))
        self.assertEqual(r_lingao["state"], "WAYPOINT")
        self.assertEqual(r_ack["state"], "WAYPOINT")
        self.assertTrue(r_ack["planner_receipt"]["validation"]["admitted"])
        sim_b1 = simulate_ackermann_bicycle(
            r_ack["native_poses"],
            published_grid=grid_b1,
            live_grid=grid_b1,
            bounds=[0.0, 0.0, 15.0, 11.0],
            vehicle_profile=BUILTIN_VEHICLE_PROFILES["ackermann_wheeled"],
            start_pose=start,
            goal_pose=goal,
        )
        self.assertTrue(sim_b1["reached"], sim_b1)

        # B2: Tight L-corridor (width 1.0m, 90-degree bend) with NO wide detour:
        # LingAo (footprint 0.28m, rotates in place) passes; Ackermann (R_min 1.15m) MUST report unreachable!
        grid_b2 = _make_grid(45, 45, res=0.2, fill=100)  # 9m x 9m all blocked initially
        # Carve horizontal corridor y in [1.4..2.4] (1.0m wide), x in [0.8..5.0]
        _fill_rect(grid_b2, 0.8, 1.4, 5.0, 2.4, 0)
        # Carve vertical corridor x in [4.0..5.0] (1.0m wide), y in [1.4..7.6]
        _fill_rect(grid_b2, 4.0, 1.4, 5.0, 7.6, 0)
        start_b2 = [1.4, 1.9, 0.0]
        goal_b2 = [4.5, 6.8, math.pi / 2.0]
        ref_b2 = _map_ref(grid_b2, map_id="site_b2", revision="rev-b2")
        r_lingao_b2 = route(_base_request(
            grid_b2, start_b2, goal_b2, start_pose=start_b2, goal_pose=goal_b2,
            vehicle_profile="lingao_wheeled", map_ref=ref_b2, localization=_fresh_loc(),
        ))
        r_ack_b2 = route(_base_request(
            grid_b2, start_b2, goal_b2, start_pose=start_b2, goal_pose=goal_b2,
            vehicle_profile="ackermann_wheeled", map_ref=ref_b2, localization=_fresh_loc(),
        ))
        self.assertEqual(r_lingao_b2["state"], "WAYPOINT")
        self.assertEqual(r_ack_b2["state"], "PARTIAL")

    def test_same_nl_entity_map_switching_profile_through_survey_preview(self):
        import tempfile

        grid = _make_grid(50, 40, res=0.2)
        ref = _map_ref(grid, map_id="campus_sdd097", revision="rev-97")
        semantic = [
            {
                "entity_id": "ent-east-bay",
                "name": "东门泊位",
                "state": "confirmed",
                "anchor": [8.0, 6.0],
                "entrance_pose": [7.4, 5.6, math.pi / 2.0],
                "aliases": ["东门停车位"],
            }
        ]
        publication = {
            "status": "ok",
            "map_ref": ref,
            "grid": grid,
            "semantic": semantic,
            "avoid": [],
            "manifest": {"bounds": [0.0, 0.0, 10.0, 8.0]},
        }

        class _StubRover:
            def snapshot(self):
                return {
                    "pose": {"x": 1.6, "y": 2.0, "yaw": 0.0, "frame": "map"},
                    "pose_stamp_ns": 10_000_000_000,
                    "ros_now_ns": 10_050_000_000,
                    "stamp": 10_000_000_000,
                    "grid": grid,
                }

        def _services(row, service_name, payload):
            if service_name == "map.load":
                row["bindings"][service_name] = {"service": service_name, "version": "1.0"}
                return publication
            if service_name == "map.semantic_resolve":
                row["bindings"][service_name] = {"service": service_name, "version": "1.0"}
                return {**semantic[0], "state": "resolved"}
            if service_name == "planning.survey_route":
                row["bindings"][service_name] = {"service": service_name, "version": "1.8.0"}
                return route(payload)
            raise AssertionError(f"unexpected service {service_name}")

        with tempfile.TemporaryDirectory() as tmp:
            survey = Survey(
                rover=_StubRover(),
                config={
                    "radius": 0.28,
                    "clearance_margin_m": 0.10,
                    "max_step": 0.80,
                    "execution_mode": "continuous_path",
                },
                state=Path(tmp) / "survey.json",
                directory=Path(tmp),
                agent="http://127.0.0.1:1",
            )
            survey.service = _services
            survey.rows["@map/campus_sdd097/rev-97"] = {
                "kind": "map_import",
                "status": "SUCCEEDED",
                "promoted": True,
                "map_ref": ref,
                "area": [0.0, 0.0, 10.0, 8.0],
                "markers": [],
                "coverage": {"ratio": 1.0},
            }

            p_lingao = survey.preview({
                "operation_id": "op-preview-lingao",
                "version": "1.1",
                "arguments": {"place": "东门泊位"},
                "vehicle_profile": "lingao_wheeled",
            })
            p_ack = survey.preview({
                "operation_id": "op-preview-ackermann",
                "version": "1.1",
                "arguments": {"place": "东门泊位"},
                "vehicle_profile": "ackermann_wheeled",
            })
            self.assertEqual(p_lingao["state"], "SUCCEEDED")
            self.assertEqual(p_ack["state"], "SUCCEEDED")
            self.assertFalse(p_lingao["evidence"]["motion_dispatched"])
            self.assertFalse(p_ack["evidence"]["motion_dispatched"])
            self.assertEqual(p_lingao["evidence"]["destination"]["entity_id"], p_ack["evidence"]["destination"]["entity_id"])
            self.assertEqual(p_lingao["evidence"]["map_ref"]["digest"], p_ack["evidence"]["map_ref"]["digest"])
            self.assertEqual(p_lingao["evidence"]["planner_receipt"]["vehicle_profile_id"], "lingao_wheeled")
            self.assertEqual(p_ack["evidence"]["planner_receipt"]["vehicle_profile_id"], "ackermann_wheeled")
            self.assertTrue(p_ack["evidence"]["planner_receipt"]["validation"]["kinematically_feasible"])


if __name__ == "__main__":
    unittest.main()
