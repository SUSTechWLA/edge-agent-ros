"""Simulation fault-injection suite for 0-LLM Calibration, Exploration, and Smooth Local Navigation (SDD-074 AC-5 & SDD-067)."""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from agent import planning
from calibration import circle_target, front_placement, view_planner
from calibration.board_session import Station
from edge_contracts.occupancy import Grid
from edge_contracts.spatial_facts import rotation as _rigid_rows
from exploration.survey_route import route as plan_survey_route
from exploration.survey_strategy import frontier as plan_survey_frontier
from navigation.planar_pose import wrap_yaw
from navigation.view_motion_actors import command_to_goal, hardware_motion_params, ramp_twist
from navigation.view_motion_site import OPERATOR_LOCK_FILE, ViewLedger
from physical_ledger import PhysicalError
from system.four_hole_scene import HOLES, K, PROFILE as FOUR_HOLE_PROFILE, render as render_four_hole


REPO_ROOT = Path(__file__).resolve().parents[1]
STATION_DIR = REPO_ROOT / "calibration" / "station"


def _make_perimeter_scan(stamp_ns: int, *, default_range_m: float = 5.5, blocked_all: bool = False) -> dict:
    n = 360
    inc = math.tau / n
    r_val = 0.28 if blocked_all else default_range_m
    return {
        "frame": "fixture_clearance",
        "stamp_ns": stamp_ns,
        "range_m": 12.0,
        "angle_min": -math.pi,
        "angle_step": inc,
        "ranges_m": [r_val] * n,
    }


def _board_in_sensors(
    profile: dict,
    rover_xy_yaw: tuple[float, float, float],
    board_world_xyz_yaw: tuple[float, float, float, float],
):
    """Project a world-fixed upright 4-hole ArUco board into rover camera & front Mid-360 frames."""
    rx, ry, ryaw = rover_xy_yaw
    bx, by, bz, byaw = board_world_xyz_yaw
    c_r, s_r = math.cos(ryaw), math.sin(ryaw)
    # World -> base_link
    dx_w, dy_w = bx - rx, by - ry
    cx_b = c_r * dx_w + s_r * dy_w
    cy_b = -s_r * dx_w + c_r * dy_w
    cz_b = bz
    board_yaw_b = wrap_yaw(byaw - ryaw)

    # Board normal in base_link points back toward robot (-x when byaw == pi or facing robot)
    # Define board local axes in base_link: +X_board = right-from-viewer, +Y_board = down-from-viewer, +Z_board = away-from-viewer
    # At board_yaw_b == 0, board faces -X_base (viewer looks along +X_base):
    cb, sb = math.cos(board_yaw_b), math.sin(board_yaw_b)
    # X_board (viewer right) = [sb, -cb, 0]; Y_board (viewer down) = [0, 0, -1]; Z_board (away) = [cb, sb, 0]
    r_base_board = np.array([
        [sb, 0.0, cb],
        [-cb, 0.0, sb],
        [0.0, -1.0, 0.0],
    ], dtype=float)
    t_base_board = np.array([cx_b, cy_b, cz_b], dtype=float)

    bc = np.asarray(_rigid_rows(profile["extrinsics"]["rgbd"]["translation_m"],
                                profile["extrinsics"]["rgbd"]["rotation_xyzw"]), dtype=float)
    r_bc, t_bc = bc[:, :3], bc[:, 3]
    # T_cam_board = inv(T_base_cam) @ T_base_board
    r_cam_board = r_bc.T @ r_base_board
    t_cam_board = r_bc.T @ (t_base_board - t_bc)
    rvec, _ = cv2.Rodrigues(r_cam_board)

    bl = np.asarray(_rigid_rows(profile["capture_view_envelope"]["translation_m"],
                                profile["capture_view_envelope"]["rotation_xyzw"]), dtype=float)
    r_bl, t_bl = bl[:, :3], bl[:, 3]
    r_lidar_board = r_bl.T @ r_base_board
    t_lidar_board = r_bl.T @ (t_base_board - t_bl)
    return (rvec.ravel(), t_cam_board), (r_lidar_board, t_lidar_board), (cx_b, cy_b, cz_b)


def _synth_lidar_board_cloud(r_lb: np.ndarray, t_lb: np.ndarray, rng: np.random.Generator, *, n_pts: int = 8500) -> np.ndarray:
    xy = rng.uniform([-0.70, -0.50], [0.70, 0.50], size=(n_pts, 2))
    for hole in HOLES:
        xy = xy[np.linalg.norm(xy - hole, axis=1) > 0.12]
    pts_board = np.column_stack((xy, rng.normal(0.0, 0.0015, len(xy))))
    return pts_board @ r_lb.T + t_lb


def _pack_archive_b64(rgb: np.ndarray, k_mat: np.ndarray, cloud_front: np.ndarray, stamp_ns: int, nav_ctx: dict | None = None):
    meta = {
        "stamp_ns": stamp_ns,
        "stamps_ns": {"camera": stamp_ns, "info": stamp_ns, "front": stamp_ns},
        "frames": {"camera": "camera_color_optical_frame", "front": "front_mid360"},
        "received_unix_ns": stamp_ns,
    }
    if nav_ctx is not None:
        meta["navigation"] = nav_ctx
    buf = io.BytesIO()
    np.savez(
        buf,
        rgb=rgb,
        k=np.asarray(k_mat, dtype=np.float64),
        cloud_front=np.asarray(cloud_front, dtype=np.float32),
        metadata=json.dumps(meta),
    )
    raw = buf.getvalue()
    return base64.b64encode(raw).decode("ascii"), hashlib.sha256(raw).hexdigest()


class AutonomousSimFaultSuiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile = json.loads((STATION_DIR / "lingao-orin-nx-mobile.example.json").read_bytes())

    def test_ac5a_operator_lock_persists_across_tasks_until_original_owner_confirms(self):
        """A new task, restart or retry cannot serve as evidence that the operator left."""
        ledger_dir = Path(self.tmp.name) / "ledger"
        ledger_dir.mkdir()
        pin = {
            "class": "physical",
            "plugin_id": "navigation.pose_motion",
            "name": "move_to_pose",
            "version": "1.5.11",
            "resource_id": "rover.base",
            "provider_id": "navigation.pose_executor",
            "verifier_id": "navigation.pose_witness",
            "content_digest": "a" * 64,
            "binding": "b" * 64,
        }
        site = {
            "pin": pin,
            "lease_ms": 60000,
            "health_ttl_ms": 5000,
            "min_quiet_ns": 1_500_000_000,
            "chassis_profile_sha256": "c" * 64,
        }
        fake_lock_file = Path(self.tmp.name) / "operator_board_lock"
        with patch("navigation.view_motion_site.OPERATOR_LOCK_FILE", fake_lock_file):
            ledger = ViewLedger(ledger_dir, "boot-sim-1")
            try:
                ledger.install(site, owner_locked=True)
                ledger.set_operator_lock("task-old-timeout", "task-old-timeout/step/2", "pitch_toward_robot")
                self.assertTrue(fake_lock_file.exists())
                # Intra-task reservation on task-old-timeout MUST fail closed
                self.assertTrue(ledger.is_operator_locked("task-old-timeout"))
                with self.assertRaisesRegex(PhysicalError, "operator has not confirmed"):
                    ledger._reserve_step("task-old-timeout", 3, {"args": {"goal_ref": "view." + "1" * 20}})

                ledger.close()
                ledger = ViewLedger(ledger_dir, "boot-sim-1")
                self.assertTrue(ledger.is_operator_locked("task-fresh-new"))
                with self.assertRaisesRegex(PhysicalError, "operator has not confirmed"):
                    ledger._reserve_step("task-fresh-new", 3, {})
                with self.assertRaisesRegex(PhysicalError, "only the task"):
                    ledger.clear_operator_lock("task-fresh-new", time.time_ns())
                with self.assertRaisesRegex(PhysicalError, "another task"):
                    ledger.set_operator_lock("task-fresh-new", "new-op", "new-board")
                self.assertEqual(ledger.operator_lock_info()["task_id"], "task-old-timeout")
                confirmation = time.time_ns()
                receipt = ledger.clear_operator_lock("task-old-timeout", confirmation)
                self.assertEqual(ledger.clear_operator_lock("task-old-timeout", time.time_ns()), receipt)
                ledger.set_operator_lock("task-old-timeout", "task-old-timeout/step/4", "next-adjustment")
                with self.assertRaisesRegex(PhysicalError, "current operator lock"):
                    ledger.clear_operator_lock("task-old-timeout", confirmation)
                marker = fake_lock_file.read_bytes()
                fake_lock_file.write_text('{"task_id":"another-task","op":"another-op"}')
                with self.assertRaisesRegex(PhysicalError, "only the task"):
                    ledger.clear_operator_lock("task-old-timeout", time.time_ns())
                self.assertTrue(ledger.operator_lock_info()["locked"])
                fake_lock_file.write_bytes(marker)
                ledger.clear_operator_lock("task-old-timeout", time.time_ns())
                fake_goal = {
                    "goal_ref": "view." + "2" * 20,
                    "translation_heading": [0.45, 0.0, 0.0],
                    "stamp_ns": 1000,
                    "source_operation": "task-fresh-new/step/2",
                    "archive_sha256": "d" * 64,
                }
                with patch("navigation.view_motion_site.resolve_live", return_value=fake_goal):
                    op_id = ledger._reserve_step(
                        "task-fresh-new",
                        3,
                        {
                            "tool": "move_to_pose",
                            "version": "1.5.11",
                            "binding": pin["binding"],
                            "args": {"goal_ref": fake_goal["goal_ref"]},
                            "physical_pin": pin,
                        },
                    )
                self.assertEqual(op_id, "task-fresh-new/step/3")
                self.assertFalse(fake_lock_file.exists())
            finally:
                ledger.close()

        # Also verify Station pause/resume does NOT fabricate a zone-clear lock unless operator assist was active
        station = Station(self.profile, Path(self.tmp.name) / "station", STATION_DIR / "plugins" / "runtime")
        station.data["tasks"]["t-auto"] = {"profile": station.fingerprint, "poses": [], "bindings": {}}
        station.data["last_calibration"] = "t-auto"
        station.pause_task({"task_id": "t-auto", "reason": "brief check"})
        resumed = station.resume_task({"task_id": "t-auto"})
        self.assertFalse(resumed["operator_zone_clear_required"])

        station.data["tasks"]["t-assist"] = {
            "profile": station.fingerprint,
            "poses": [],
            "bindings": {},
            "operator_zone_clear_required": True,
            "chassis_locked_for_operator": True,
        }
        station.pause_task({"task_id": "t-assist"})
        resumed_assist = station.resume_task({"task_id": "t-assist"})
        self.assertTrue(resumed_assist["operator_zone_clear_required"])

    def test_ac5b_240k_room_clutter_and_person_behind_board_roi_10x_speedup_and_fallback(self):
        """Camera-prior 3D ROI extracts 4 holes in <0.5s amidst 240k room points + person behind board, with fallback."""
        rng = np.random.default_rng(20261202)
        (_, t_cam), (r_lb, t_lb), _ = _board_in_sensors(
            self.profile, (0.0, 0.0, 0.0), (3.85, -0.42, 0.50, 0.0)
        )
        board_pts = _synth_lidar_board_cloud(r_lb, t_lb, rng, n_pts=7500)

        # Person standing 0.35 m behind the board (rays passing through the 4 holes hit the person's torso!)
        person_board_frame = np.column_stack((
            rng.uniform(-0.35, 0.35, 4500),
            rng.uniform(-0.45, 0.45, 4500),
            rng.uniform(0.32, 0.42, 4500),
        ))
        person_pts = person_board_frame @ r_lb.T + t_lb

        # 230,000 indoor room points: floor, ceiling, walls, desks, chairs
        clutter_pts = np.concatenate([
            rng.uniform([0.5, -2.5, -1.2], [4.4, 2.5, -1.16], size=(85000, 3)),
            rng.uniform([0.5, -2.45, -1.2], [4.4, -2.40, 1.2], size=(50000, 3)),
            rng.uniform([0.5, 2.40, -1.2], [4.4, 2.45, 1.2], size=(50000, 3)),
            rng.uniform([4.25, -2.4, -1.2], [4.30, 2.4, 1.2], size=(30000, 3)),
            rng.uniform([1.4, 0.65, -0.8], [2.2, 1.35, 0.1], size=(15000, 3)),
        ])
        full_240k = np.vstack((board_pts, person_pts, clutter_pts))
        self.assertGreaterEqual(len(full_240k), 240_000)

        solver_cfg = {
            **self.profile["solver"],
            "four_hole_board": self.profile["four_hole_board"],
        }
        from calibration.board_provider import _camera_to_lidar_hint
        hint_xyz = _camera_to_lidar_hint(self.profile, {"center_m": t_cam.tolist()}, "front_mid360")
        self.assertIsNotNone(hint_xyz)

        t0 = time.perf_counter()
        detected = circle_target.observe_lidar(full_240k, solver_cfg, hint_center_m=hint_xyz)
        elapsed_s = time.perf_counter() - t0

        self.assertIsNotNone(detected, "ROI-guided 4-hole detection must succeed under 240k clutter + person behind board")
        self.assertEqual(len(detected["holes_m"]), 4)
        np.testing.assert_allclose(detected["center_m"], HOLES.mean(axis=0) @ r_lb[:, :2].T + t_lb, atol=0.008)
        self.assertLess(elapsed_s, 0.50, f"Expected <0.50s with camera-prior ROI, took {elapsed_s:.3f}s")

        # Corrupt hint_center_m completely -> must seamlessly fall back to full uncropped cloud and still succeed
        fallback = circle_target.observe_lidar(board_pts, solver_cfg, hint_center_m=[-2.5, 2.5, 1.2])
        self.assertIsNotNone(fallback)
        self.assertEqual(len(fallback["holes_m"]), 4)

    def test_ac5c_camera_guided_sweet_spot_auto_approach_and_boxed_in_fallback_0_llm(self):
        """Board at 4.15m (-0.52m lateral) with far-range LiDAR dropout auto-approaches to ~2.4m and completes 0-LLM calibration."""
        rng = np.random.default_rng(7405)
        board_world = (4.15, -0.52, 0.50, 0.0)
        rover_pose = [0.0, 0.0, 0.0]
        sim_stamp_ns = [10_000_000_000]
        perimeter_blocked = [False]
        llm_calls: list = []

        station_root = Path(self.tmp.name) / "cal_e2e"
        station = Station(self.profile, station_root, STATION_DIR / "plugins" / "runtime")
        from calibration import board_provider

        def sim_service(task, name, body):
            if name == "frame":
                sim_stamp_ns[0] += 120_000_000
                ts = sim_stamp_ns[0]
                (rvec, t_cam), (r_lb, t_lb), base_xyz = _board_in_sensors(
                    self.profile, tuple(rover_pose), board_world
                )
                rgb = render_four_hole(rvec, t_cam)
                dist_m = math.hypot(base_xyz[0], base_xyz[1])
                # Simulate real-world far-range Mid-360 dropout beyond 3.30 m!
                if dist_m > 3.30:
                    cloud = rng.uniform([1.5, -1.0, -0.5], [3.8, 1.0, 0.5], size=(600, 3))
                else:
                    cloud = _synth_lidar_board_cloud(r_lb, t_lb, rng, n_pts=8000)
                nav_ctx = None
                if body.get("mode") == "navigation":
                    rx, ry, ryaw = rover_pose
                    nav_ctx = {
                        "robot": {
                            "frame": "boot_odom",
                            "epoch": "a" * 32 + ":1",
                            "stamp_ns": ts,
                            "position_m": [rx, ry, 0.0],
                            "orientation_xyzw": [0.0, 0.0, math.sin(ryaw / 2), math.cos(ryaw / 2)],
                            "yaw_rad": ryaw,
                        },
                        "scan": _make_perimeter_scan(ts, blocked_all=perimeter_blocked[0]),
                    }
                arch, _ = _pack_archive_b64(rgb, K, cloud, ts, nav_ctx=nav_ctx)
                return {
                    "archive": arch,
                    "streams": {"camera": {"fresh": True}, "info": {"fresh": True}, "front": {"fresh": True}},
                }
            if name == "detect":
                cfg = {**self.profile["solver"], "four_hole_board": self.profile["four_hole_board"]}
                return board_provider.detect(body, cfg, STATION_DIR / "recognizers")
            if name == "measure":
                cfg = {**self.profile["solver"], "four_hole_board": self.profile["four_hole_board"]}
                return board_provider.measure(body, cfg, station.method, station_profile=self.profile)
            if name == "views":
                cfg = {**self.profile["solver"], "four_hole_board": self.profile["four_hole_board"]}
                return view_planner.plan_views(
                    body["task_id"], body["operation_id"], body["observation"],
                    body["camera"], body["prior"], dict(self.profile, solver=cfg),
                    method=station.method, collection=body.get("collection"),
                )
            if name == "fit":
                cfg = {**self.profile["solver"], "four_hole_board": self.profile["four_hole_board"]}
                return {"candidate": station.method.call("fit", body["observations"], cfg)}
            if name == "verify":
                cfg = {**self.profile["solver"], "four_hole_board": self.profile["four_hole_board"]}
                return station.method.call("verify", body["candidate"], body["observations"], cfg)
            raise AssertionError(f"unexpected service {name}")

        # Build tool catalog matching autonomous calibration station
        caps = {}
        for tool_file in sorted((STATION_DIR / "tools").glob("*.json")):
            desc = json.loads(tool_file.read_bytes())
            caps[desc["id"]] = desc
        move_pin = {
            "class": "physical",
            "plugin_id": "navigation.pose_motion",
            "name": "move_to_pose",
            "version": "1.5.11",
            "resource_id": "rover.base",
            "provider_id": "navigation.pose_executor",
            "verifier_id": "navigation.pose_witness",
            "content_digest": "sha256:" + "e" * 64,
            "binding": "sha256:" + "f" * 64,
        }
        caps["move_to_pose"] = {
            "id": "move_to_pose",
            "version": "1.5.11",
            "effect": "actuation",
            "parameters": {"goal_ref": "string"},
            "description": "Drive rover to approved capture pose.",
            "_physical": move_pin,
        }
        grants_env = {
            "EDGE_FEEDBACK_GOAL_MOTION_GRANTS": str(STATION_DIR / "autonomous-board-motion.json"),
            "EDGE_SKILL_WORKFLOWS": "1",
        }
        policy_path = STATION_DIR / "feedback.json"

        task_id = "sim-autocal-sweetspot"
        agent_task = {"id": task_id, "text": "请完成传感器自主标定", "state": "PLANNING", "steps": []}
        station_task = station.data["tasks"].setdefault(
            task_id,
            {
                "profile": station.fingerprint,
                "poses": [],
                "bindings": {},
                "goal_tool": "verify_sensor_extrinsics",
                "active_view_requested": True,
            },
        )
        station.data["last_calibration"] = task_id

        tool_to_kind = {
            "sensor_calibration_status": "status",
            "inspect_calibration_view": "inspect",
            "plan_capture_views": "plan-views",
            "record_board_sample": "record",
            "adjust_calibration_board": "board-adjust",
            "fit_sensor_extrinsics": "fit",
            "verify_sensor_extrinsics": "verify",
        }
        latest_candidates_by_ref: dict[str, dict] = {}
        max_lin_accel_seen = 0.0
        max_ang_accel_seen = 0.0

        def forbid_llm(*_args, **_kwargs):
            llm_calls.append(True)
            raise AssertionError("0-LLM calibration Skill must never invoke LLM!")

        with patch.dict("os.environ", grants_env, clear=False), \
             patch.object(station, "service", side_effect=sim_service), \
             patch.object(station, "hardware_operator_locked", return_value=False), \
             patch.object(station, "intent", return_value="verify_sensor_extrinsics"), \
             patch("calibration.board_session.avi", return_value=b"RIFFsimavi"), \
             patch("calibration.board_session.time.sleep"):
            for step_idx in range(1, 28):
                prov, planned_steps = planning.feedback_plan(
                    agent_task,
                    caps,
                    policy_path,
                    None,
                    model_profile={"url": "http://unused", "model": "none"},
                    model_request=forbid_llm,
                    use_skills=True,
                )
                self.assertEqual(prov, "skill/sensor_calibration@1.0.0")
                step = copy.deepcopy(planned_steps[-1])
                op_id = f"{task_id}/step/{step_idx}"
                step["operation_id"] = op_id
                tool_name = step["tool"]

                if tool_name == "move_to_pose":
                    goal_ref = step["args"]["goal_ref"]
                    cand = latest_candidates_by_ref[goal_ref]
                    gx, gy, gyaw = (cand["base_goal"][k] for k in ("x_m", "y_m", "yaw_rad"))
                    rx, ry, ryaw = rover_pose
                    target_world = (
                        rx + math.cos(ryaw) * gx - math.sin(ryaw) * gy,
                        ry + math.sin(ryaw) * gx + math.cos(ryaw) * gy,
                        wrap_yaw(ryaw + gyaw),
                    )
                    # Simulate smooth chassis actuation with command_to_goal + ramp_twist
                    stage = "pivot"
                    vw = (0.0, 0.0)
                    dt = 0.045
                    hw_params = hardware_motion_params(True)
                    rev_mps = 0.14 if gx < 0 else 0.0
                    for _ in range(900):
                        tv, tw, stage = command_to_goal(
                            tuple(rover_pose), target_world, stage,
                            reverse_mps=rev_mps,
                            limits={"forward_mps": 0.18, "yaw_radps": 0.25},
                            **hw_params,
                        )
                        if stage == "arrived":
                            vw = (0.0, 0.0)
                            break
                        nvw = ramp_twist(vw, (tv, tw), dt)
                        max_lin_accel_seen = max(max_lin_accel_seen, abs(nvw[0] - vw[0]) / dt)
                        max_ang_accel_seen = max(max_ang_accel_seen, abs(nvw[1] - vw[1]) / dt)
                        vw = nvw
                        rover_pose[0] += vw[0] * math.cos(rover_pose[2]) * dt
                        rover_pose[1] += vw[0] * math.sin(rover_pose[2]) * dt
                        rover_pose[2] = wrap_yaw(rover_pose[2] + vw[1] * dt)
                    self.assertEqual(stage, "arrived")
                    sim_stamp_ns[0] += 1_600_000_000
                    stop_stamp = sim_stamp_ns[0]
                    station_task["motion_seen"] = True
                    station_task["verified_motion_stop"] = {
                        "operation_id": op_id,
                        "sensor_stamp_ns": stop_stamp,
                        "goal_ref": goal_ref,
                    }
                    step["physical_pin"] = dict(step["physical_pin"], reservation_id=op_id)
                    step["status"] = "SUCCEEDED"
                    step["evidence"] = {
                        "verifier_id": "navigation.pose_witness",
                        "verification": {
                            "operation_id": op_id,
                            "sensor_clock_id": self.profile["clock_domain"],
                            "sensor_stamp_ns": stop_stamp,
                        },
                    }
                else:
                    if step_idx == 2 and tool_name == "inspect_calibration_view":
                        station_task["placement_operation"] = op_id
                    ev = station.perform(task_id, station_task, tool_to_kind[tool_name], op_id, step.get("args", {}))
                    if tool_name == "plan_capture_views":
                        latest_candidates_by_ref = {
                            c["candidate_ref"]: c for c in (ev.get("candidates") or [])
                        }
                    step["status"] = "SUCCEEDED"
                    step["evidence"] = ev
                agent_task["steps"].append(step)
                if tool_name == "verify_sensor_extrinsics" and step["evidence"].get("verified") is True:
                    break

        self.assertEqual(llm_calls, [], "Zero LLM calls must be used across the entire autonomous calibration")
        self.assertEqual(agent_task["steps"][-1]["tool"], "verify_sensor_extrinsics")
        self.assertTrue(agent_task["steps"][-1]["evidence"].get("verified"))
        self.assertGreaterEqual(len(station_task["poses"]), 5)
        # First inspect confirmed via camera-guided approach despite 4.15m initial LiDAR dropout!
        inspect_step = next(s for s in agent_task["steps"] if s["tool"] == "inspect_calibration_view")
        self.assertTrue(inspect_step["evidence"]["front_placement_confirmed"])
        self.assertTrue(inspect_step["evidence"]["camera_guided_approach"])
        # First move drove from 4.15m straight into the ~2.4m sweet spot!
        first_plan = next(s for s in agent_task["steps"] if s["tool"] == "plan_capture_views")
        self.assertTrue(first_plan["evidence"]["view_options"][0]["sweet_spot_approach"])
        self.assertLessEqual(first_plan["evidence"]["view_options"][0]["target_range_m"], 2.78)
        self.assertLessEqual(max_lin_accel_seen, 0.50)
        self.assertLessEqual(max_ang_accel_seen, 1.15)

        # Fault injection: Boxed-in rover (obstacles at 0.40m all around) -> 1-step transition to adjust_calibration_board
        perimeter_blocked[0] = True
        station_boxed = Station(self.profile, Path(self.tmp.name) / "cal_boxed", STATION_DIR / "plugins" / "runtime")
        boxed_task = station_boxed.data["tasks"].setdefault(
            "boxed-cal",
            {
                "profile": station_boxed.fingerprint,
                "poses": [],
                "bindings": {},
                "goal_tool": "verify_sensor_extrinsics",
                "active_view_requested": True,
            },
        )
        with patch.object(station_boxed, "service", side_effect=sim_service), \
             patch.object(station_boxed, "hardware_operator_locked", return_value=False), \
             patch.object(station_boxed, "engage_operator_lock"):
            boxed_plan = station_boxed.perform("boxed-cal", boxed_task, "plan-views", "boxed-cal/step/3", {})
        self.assertEqual(boxed_plan["outcome"], "operator_angle_needed")
        self.assertTrue(boxed_plan["board_operator_needed"])

    def test_ac5d_autonomous_exploration_with_doorway_and_unreachable_sealed_island(self):
        """Multi-room exploration clears reachable rooms via doorway and handles sealed unreachable island without looping."""
        width, height, res = 44, 44, 0.10
        cells = [-1] * (width * height)

        def set_wall(x0, y0, x1, y1):
            for r in range(height):
                wy = -2.2 + (r + 0.5) * res
                for c in range(width):
                    wx = -2.2 + (c + 0.5) * res
                    if x0 <= wx <= x1 and y0 <= wy <= y1:
                        cells[r * width + c] = 100

        # Outer boundary walls + center dividing wall with a 1.1m doorway + sealed unreachable corner box
        set_wall(-2.2, -2.2, 2.2, -2.05)
        set_wall(-2.2, 2.05, 2.2, 2.2)
        set_wall(-2.2, -2.2, -2.05, 2.2)
        set_wall(2.05, -2.2, 2.2, 2.2)
        set_wall(-0.05, -2.2, 0.05, -0.55)
        set_wall(-0.05, 0.55, 0.05, 2.2)
        # Sealed 0.6x0.6m pocket in top-right corner [1.3, 1.3]..[2.05, 2.05]
        set_wall(1.25, 1.25, 2.05, 1.35)
        set_wall(1.25, 1.25, 1.35, 2.05)

        def reveal_from(pose_xy, sensor_range=1.35):
            px, py = pose_xy
            for r in range(height):
                wy = -2.2 + (r + 0.5) * res
                for c in range(width):
                    idx = r * width + c
                    if cells[idx] == 100:
                        continue
                    wx = -2.2 + (c + 0.5) * res
                    dist = math.hypot(wx - px, wy - py)
                    if dist > sensor_range:
                        continue
                    # Raycast line-of-sight so sealed pocket behind walls stays genuinely unknown (-1)!
                    steps = max(1, int(math.ceil(dist / 0.04)))
                    blocked = False
                    for k in range(1, steps):
                        sx = px + (wx - px) * (k / steps)
                        sy = py + (wy - py) * (k / steps)
                        sc = int((sx + 2.2) / res)
                        sr = int((sy + 2.2) / res)
                        if 0 <= sc < width and 0 <= sr < height and cells[sr * width + sc] == 100:
                            blocked = True
                            break
                    if not blocked:
                        cells[idx] = 0

        pose = [-1.1, 0.0]
        reveal_from(pose)
        visited: list[list[float]] = []
        avoid: list[dict] = []
        bounds = [-2.0, -2.0, 2.0, 2.0]

        for _ in range(45):
            grid_msg = {
                "frame": "odom",
                "width": width,
                "height": height,
                "resolution": res,
                "origin": [-2.2, -2.2, 0.0],
                "cells": list(cells),
            }
            out = plan_survey_frontier({
                "grid": grid_msg,
                "pose": pose,
                "bounds": bounds,
                "footprint_radius": 0.24,
                "min_step": 0.12,
                "max_step": 0.85,
                "visited": visited,
                "avoid": avoid,
                "mode": "frontier",
            })
            if out["state"] != "WAYPOINT":
                # Sealed island left unknown -> verify autonomous deferral marks it and finishes PARTIAL cleanly
                self.assertIn(out["state"], ("PARTIAL", "COMPLETE"))
                break
            pose = list(out["goal"])
            visited.append(pose)
            reveal_from(pose)

        # Verify robot crossed through the doorway into the right room (x > 0.5) and explored >82% of total area
        self.assertTrue(any(p[0] > 0.5 for p in visited), f"Expected doorway traversal into right room, visited={visited}")
        known_ratio = sum(1 for c in cells if c >= 0) / len(cells)
        self.assertGreater(known_ratio, 0.82)

    def test_ac5e_smooth_local_map_continuous_navigation_around_obstacle_zero_mid_stops(self):
        """Local-map continuous navigation glides smoothly around obstacle with zero intermediate stops and bounded dv/dt."""
        side, res = 72, 0.10
        cells = [0] * (side * side)
        # Vertical obstacle barrier at x in [3.4, 3.7], y in [1.4, 4.3] forcing a smooth curve detour above y=4.3
        obstacle_pts: list[tuple[float, float]] = []
        for r in range(14, 43):
            for c in range(34, 37):
                cells[r * side + c] = 100
                obstacle_pts.append(((c + 0.5) * res, (r + 0.5) * res))

        grid_msg = {
            "width": side,
            "height": side,
            "origin": [0.0, 0.0, 0.0],
            "resolution": res,
            "frame": "odom",
            "cells": cells,
        }
        start_xy = [1.2, 3.0]
        goal_xy = [5.8, 3.0]
        plan = plan_survey_route({
            "published_grid": grid_msg,
            "live_grid": grid_msg,
            "pose": start_xy,
            "goal": goal_xy,
            "bounds": [0.2, 0.2, 7.0, 7.0],
            "footprint_radius": 0.28,
            "clearance_margin_m": 0.45,
            "max_step": 0.85,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
            "allow_live_window": True,
        })
        self.assertEqual(plan["state"], "WAYPOINT")
        waypoints = plan["through_points"]
        self.assertGreaterEqual(len(waypoints), 4)
        self.assertIsNotNone(plan.get("route_curve"))

        # Simulate EdgeGateway ReferencePath + smooth cosine/curvature regulated pursuit + trapezoidal slew-rate limiter
        seg_idx = 0
        along = 0.0

        def ref_target(rx: float, ry: float, lookahead: float = 0.65):
            nonlocal seg_idx, along

            def seg_len(i: int) -> float:
                return math.hypot(waypoints[i + 1][0] - waypoints[i][0], waypoints[i + 1][1] - waypoints[i][1])

            def proj(i: int) -> float:
                ax, ay = waypoints[i]
                bx, by = waypoints[i + 1]
                ln = seg_len(i)
                return max(0.0, min(ln, ((rx - ax) * (bx - ax) + (ry - ay) * (by - ay)) / ln)) if ln > 1e-9 else 0.0

            def perr(i: int, at: float) -> float:
                ax, ay = waypoints[i]
                bx, by = waypoints[i + 1]
                ln = max(seg_len(i), 1e-9)
                f = at / ln
                return math.hypot(rx - ax - f * (bx - ax), ry - ay - f * (by - ay))

            along = max(along, proj(seg_idx))
            while seg_idx + 2 < len(waypoints):
                nxt = proj(seg_idx + 1)
                if along + 1e-6 < seg_len(seg_idx) and not (nxt > 1e-6 and perr(seg_idx + 1, nxt) < perr(seg_idx, along)):
                    break
                seg_idx += 1
                along = nxt
            rem = seg_len(seg_idx) - along + sum(seg_len(i) for i in range(seg_idx + 1, len(waypoints) - 1))
            ahead = along + lookahead
            for i in range(seg_idx, len(waypoints) - 1):
                ln = seg_len(i)
                if ln > 1e-9 and ahead < ln:
                    ax, ay = waypoints[i]
                    bx, by = waypoints[i + 1]
                    return (ax + (bx - ax) * ahead / ln, ay + (by - ay) * ahead / ln), rem
                ahead -= ln
            return (waypoints[-1][0], waypoints[-1][1]), rem

        rx, ry, ryaw = start_xy[0], start_xy[1], 0.0
        cmd_v, cmd_w = 0.0, 0.0
        dt = 0.05
        max_v, max_w = 0.22, 0.80
        max_acc_v, max_acc_w = 0.45, 1.60
        speeds_mid_route: list[float] = []
        max_dv_dt = 0.0
        max_dw_dt = 0.0
        min_obs_dist = math.inf
        arrived = False

        for _ in range(1200):
            for ox, oy in obstacle_pts:
                d_obs = math.hypot(rx - ox, ry - oy)
                if d_obs < min_obs_dist:
                    min_obs_dist = d_obs
            (tx, ty), path_rem = ref_target(rx, ry)
            goal_rem = math.hypot(goal_xy[0] - rx, goal_xy[1] - ry)
            if goal_rem <= 0.055 and path_rem <= 0.055:
                cmd_v, cmd_w = 0.0, 0.0
                arrived = True
                break
            err = wrap_yaw(math.atan2(ty - ry, tx - rx) - ryaw)
            ld = max(math.hypot(tx - rx, ty - ry), 0.22)
            if abs(err) >= 0.95:
                tv, tw = 0.0, max(-max_w, min(max_w, 2.0 * err))
            else:
                cos_s = max(0.0, math.cos(err)) ** 2
                kappa = 2.0 * math.sin(err) / ld
                arr_v = math.sqrt(2.0 * 0.50 * max(0.0, path_rem))
                curv_v = max_v / (1.0 + 0.75 * abs(kappa))
                tv = min(max_v, arr_v, curv_v) * cos_s
                tw = max(-max_w, min(max_w, tv * kappa + 1.25 * err))
            nv = max(cmd_v - 1.5 * max_acc_v * dt, min(cmd_v + max_acc_v * dt, tv))
            nw = max(cmd_w - max_acc_w * dt, min(cmd_w + max_acc_w * dt, tw))
            max_dv_dt = max(max_dv_dt, abs(nv - cmd_v) / dt)
            max_dw_dt = max(max_dw_dt, abs(nw - cmd_w) / dt)
            cmd_v, cmd_w = nv, nw
            rx += cmd_v * math.cos(ryaw) * dt
            ry += cmd_v * math.sin(ryaw) * dt
            ryaw = wrap_yaw(ryaw + cmd_w * dt)
            if 0.8 < path_rem < 4.5:
                speeds_mid_route.append(cmd_v)

        self.assertTrue(arrived, f"Failed to reach goal, ended at ({rx:.3f}, {ry:.3f})")
        self.assertLessEqual(math.hypot(rx - goal_xy[0], ry - goal_xy[1]), 0.055)
        self.assertGreater(min_obs_dist, 0.45, f"Obstacle clearance violated: {min_obs_dist:.3f}m")
        self.assertGreater(min(speeds_mid_route), 0.10, "Robot must glide continuously without intermediate waypoint stops!")
        self.assertLessEqual(max_dv_dt, max_acc_v * 1.5 + 1e-6)
        self.assertLessEqual(max_dw_dt, max_acc_w + 1e-6)


if __name__ == "__main__":
    unittest.main()
