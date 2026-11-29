"""End-to-end contract tests for the 3-stage autonomous loop (SDD-067 AC-3 & AC-4):
Stage 1 calibration provenance -> Stage 2 blank-map exploration & multi-view semantic publication
-> Stage 3 zero-restart map promotion, multi-step LLM task binding, and colloquial NL navigation.
"""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from exploration.campus_semantic_signs import DEFAULT_CAMPUS_SIGNS, build_semantic_observation, check_ray_line_of_sight
from exploration.site_config import site_config
from exploration.survey_providers import MapStore
from exploration.survey_route import route
from exploration.survey_semantic import assess_semantics, resolve_place
from exploration.survey_session import (
    FRONTIER,
    LOAD,
    PUBLISH,
    RESOLVE,
    ROUTE,
    SEMANTIC,
    Survey,
    _parse_tour_queries,
)
from exploration.survey_strategy import frontier


class FakeRover:
    def __init__(self, grid):
        self.grid = grid
        self.pose = {"x": 0.0, "y": 0.0, "yaw": 0.0, "frame": "odom", "speed": 0.0, "yaw_rate": 0.0}
        self.stamp = 1_000_000_000
        self.observations = []
        self.motion_events = []
        self.action_results = {}
        self.dispatched = []

    def begin(self):
        return 900_000_000

    def snapshot(self):
        return {
            "stamp": self.stamp,
            "grid": self.grid,
            "pose": dict(self.pose),
            "scan_m": 2.4,
            "scan_stamp_ns": self.stamp,
            "pose_stamp_ns": self.stamp,
            "localization": None,
            "local_observation": None,
        }

    def dispatch(self, op, goal):
        self.dispatched.append((op, goal))
        return SimpleNamespace(accepted=True, detail="")

    def dispatch_path(self, op, points):
        self.dispatched.append((op, points))
        return SimpleNamespace(accepted=True, detail="")

    def status(self, op):
        last = self.dispatched[-1][1]
        goal_xy = last[-1] if isinstance(last[0], list) else last
        return SimpleNamespace(
            found=True,
            state="SUCCEEDED",
            verified_count=1,
            evidence=[SimpleNamespace(x=goal_xy[0], y=goal_xy[1])],
            detail="arrived",
        )


class EndToEndAutonomyLoopTests(unittest.TestCase):
    def test_stage1_calibration_receipt_flows_into_site_config_and_rejects_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_cfg = root / "site.json"
            base_cfg.write_text(
                json.dumps({"robot_id": "lingao-1", "calibration_id": "factory.default", "area": {"aliases": ["教学区"], "bounds": [-2, -2, 4, 2]}}),
                encoding="utf-8",
            )
            bad_receipt = root / "bad_cal.json"
            bad_receipt.write_text(json.dumps({"verified": False, "calibration_id": "cal.bad"}), encoding="utf-8")
            with patch.dict(os.environ, {"EDGE_SURVEY_CALIBRATION_RECEIPT": str(bad_receipt)}, clear=False):
                with self.assertRaisesRegex(ValueError, "unverified_calibration_receipt"):
                    site_config(base_cfg)

            good_receipt = root / "good_cal.json"
            good_receipt.write_text(
                json.dumps({"verified": True, "calibration_id": "cal.rev.9f8e7d6c5b4a", "task_id": "cal-task-01"}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"EDGE_SURVEY_CALIBRATION_RECEIPT": str(good_receipt)}, clear=False):
                loaded = site_config(base_cfg)
            self.assertEqual(loaded["calibration_id"], "cal.rev.9f8e7d6c5b4a")
            self.assertEqual(loaded["calibration_provenance"]["task_id"], "cal-task-01")

    def test_campus_semantic_signs_enforces_ray_occlusion_before_doorway_traversal(self):
        outdoor_sign = DEFAULT_CAMPUS_SIGNS[1]  # [3.85, 0.95]
        beams = [1.8] * 360  # Indoor wall at 1.8m blocks ray to outdoor sign (~3.96m away)
        vis_blocked, _, _ = check_ray_line_of_sight(
            (0.0, 0.0, 0.0),
            outdoor_sign["anchor"],
            angle_min=-3.14159,
            angle_increment=2 * 3.14159 / 360,
            range_min=0.08,
            range_max=8.0,
            ranges=beams,
        )
        self.assertFalse(vis_blocked)

        # Once rover drives through doorway to (2.4, 0.3), clear ray (4.5m) reveals outdoor sign
        clear_beams = [4.5] * 360
        vis_open, dist_m, ray_m = check_ray_line_of_sight(
            (2.4, 0.3, 0.0),
            outdoor_sign["anchor"],
            angle_min=-3.14159,
            angle_increment=2 * 3.14159 / 360,
            range_min=0.08,
            range_max=8.0,
            ranges=clear_beams,
        )
        self.assertTrue(vis_open)
        obs = build_semantic_observation(
            outdoor_sign,
            frame="odom",
            clock_ns=2_000_000_000,
            pose_xy_yaw=(2.4, 0.3, 0.0),
            dist_m=dist_m,
            ray_m=ray_m,
            camera_stamp_ns=2_000_000_000,
        )
        self.assertEqual(obs["label"], "教学楼门外北侧等候点")
        self.assertIn("门外北侧等候点", obs["aliases"])

    def test_blank_map_survey_promotes_fresh_map_and_executes_multistep_colloquial_nl_navigation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            map_store = MapStore(root / "maps")
            grid = {
                "width": 60,
                "height": 56,
                "resolution": 0.1,
                "origin": [-2.0, -2.8, 0.0],
                "frame": "odom",
                "cells": [0] * (60 * 56),
            }
            rover = FakeRover(grid)
            cfg = {
                "robot_id": "lingao-orin-nx",
                "calibration_id": "cal.stage1.verified.abc123",
                "radius": 0.30,
                "clearance_margin_m": 0.35,
                "max_step": 0.65,
                "execution_mode": "continuous_path",
                "max_goals": 22,
                "max_refocus": 2,
                "timeout_s": 300,
                # Intentionally set static navigation_map_id to prove Stage 2's dynamic survey ID overrides it!
                "navigation_map_id": "campus-teaching-survey",
                "area": {"aliases": ["校园教学区", "教学楼"], "bounds": [-2.0, -2.8, 4.0, 2.8]},
            }
            service = Survey(rover, cfg, root / "sessions.json", root, "http://agent:8090")

            def local_provider(row, name, body):
                row["bindings"][name] = {"plugin_id": name, "version": "1", "binding": "b" * 64}
                if name == FRONTIER:
                    return frontier(body)
                if name == SEMANTIC:
                    return assess_semantics(body)
                if name == PUBLISH:
                    return map_store.publish(body)
                if name == LOAD:
                    return map_store.load(body)
                if name == RESOLVE:
                    return resolve_place(body)
                if name == ROUTE:
                    return route(body)
                raise AssertionError(f"unexpected service {name}")

            service.service = local_provider

            # Multi-step LLM task: step 1 = survey_area(v2), step 2 = colloquial 2-stop navigate_survey_place(v6)
            task_id = "autonomy-loop-001"
            agent_task = {
                "id": task_id,
                "text": "请帮我自主探索校园教学区并建立语义地图，然后先去教学楼门外北侧等候点看看，再回到教学楼门厅",
                "state": "RUNNING",
                "planner": "ollama/deepseek-flash",
                "steps": [
                    {
                        "operation_id": f"{task_id}/step/1",
                        "tool": "survey_area",
                        "args": {"area": "校园教学区"},
                        "version": "2",
                    },
                    {
                        "operation_id": f"{task_id}/step/2",
                        "tool": "navigate_survey_place",
                        "args": {"place": "先去教学楼门外北侧等候点看看，然后再回到教学楼门厅"},
                        "version": "6",
                    },
                ],
            }

            # Verify colloquial query parser
            self.assertEqual(
                _parse_tour_queries("先去教学楼门外北侧等候点看看，然后再回到教学楼门厅"),
                ["教学楼门外北侧等候点", "教学楼门厅"],
            )

            with patch("exploration.survey_session.request", return_value=agent_task):
                r1 = service.poll(
                    "survey",
                    {
                        "version": "2",
                        "operation_id": f"{task_id}/step/1",
                        "arguments": {"area": "校园教学区"},
                        "trace": {"task_id": task_id, "parent_event_id": "ev-1"},
                    },
                )
                self.assertEqual(r1["state"], "RUNNING")

            # Step 1A: admit blank map -> EMPTY_MAP with known == 0
            service.advance(service.rows[task_id])
            self.assertEqual(service.rows[task_id]["phase"], "EMPTY_MAP")
            self.assertEqual(service.rows[task_id]["coverage"]["known"], 0)

            # Feed multi-view sensor observations in chronological order (same-tick multi-sign + second viewpoint)
            for t_ns, indoor_pose, outdoor_pose in (
                (1_500_000_000, (-0.2, -0.2, 0.0), (2.4, 0.3, 0.0)),
                (2_200_000_000, (0.3, 0.25, 0.1), (2.7, 0.65, 0.1)),
            ):
                rover.observations.append(
                    build_semantic_observation(
                        DEFAULT_CAMPUS_SIGNS[0], frame="odom", clock_ns=t_ns, pose_xy_yaw=indoor_pose,
                        dist_m=1.5, ray_m=2.5, camera_stamp_ns=t_ns,
                    )
                )
                rover.observations.append(
                    build_semantic_observation(
                        DEFAULT_CAMPUS_SIGNS[1], frame="odom", clock_ns=t_ns, pose_xy_yaw=outdoor_pose,
                        dist_m=1.4, ray_m=2.5, camera_stamp_ns=t_ns,
                    )
                )

            rover.stamp = 2_500_000_000
            service.advance(service.rows[task_id])
            self.assertEqual(service.rows[task_id]["status"], "SUCCEEDED")
            self.assertEqual(service.rows[task_id]["phase"], "MAP_PUBLISHED")
            ev1 = service.rows[task_id]["evidence"]
            self.assertEqual(ev1["calibration_id"], "cal.stage1.verified.abc123")
            confirmed_labels = {m["label"] for m in ev1["markers"] if m["status"] == "confirmed"}
            self.assertEqual(confirmed_labels, {"教学楼门厅", "教学楼门外北侧等候点"})

            # Verify durable MapStore manifest preserves Stage 1 calibration_id
            loaded_map = map_store.load({"map_id": task_id, "revision": ev1["map_ref"]["revision"]})
            self.assertEqual(loaded_map["manifest"]["metadata"]["calibration_id"], "cal.stage1.verified.abc123")

            # Step 2: Poll step 2 of the SAME multi-step LLM task -> automatically uses freshly promoted survey map!
            with patch("exploration.survey_session.request", return_value=agent_task):
                r2 = service.poll(
                    "navigate",
                    {
                        "version": "6",
                        "operation_id": f"{task_id}/step/2",
                        "arguments": {"place": "先去教学楼门外北侧等候点看看，然后再回到教学楼门厅"},
                        "trace": {"task_id": task_id, "parent_event_id": "ev-2"},
                    },
                )
                self.assertEqual(r2["state"], "RUNNING")

            nav_key = f"{task_id}.step.2"
            nav_row = service.rows[nav_key]
            # Console status lookup by parent task_id resolves active step 2 seamlessly
            self.assertEqual(service.show(task_id)["mission"]["operation_id"], f"{task_id}/step/2")

            # Drive leg 1 (to 教学楼门外北侧等候点)
            rover.stamp = 3_000_000_000
            service.advance(nav_row)
            self.assertEqual(nav_row["map_ref"]["id"], task_id)
            self.assertEqual(len(nav_row["tour_stops"]), 2)
            stop1_xy = nav_row["goal"]
            rover.pose["x"], rover.pose["y"] = stop1_xy[0], stop1_xy[1]
            rover.stamp = 3_500_000_000
            service.advance(nav_row)  # Reconcile leg 1 arrival
            rover.stamp = 3_800_000_000
            service.advance(nav_row)  # Mark stop 1 arrived & activate stop 2

            self.assertEqual(nav_row["tour_stops"][0]["status"], "arrived")
            stop2_xy = nav_row["goal"]
            rover.stamp = 4_100_000_000
            service.advance(nav_row)  # Dispatch leg 2 (to 教学楼门厅)
            rover.pose["x"], rover.pose["y"] = stop2_xy[0], stop2_xy[1]
            rover.stamp = 4_500_000_000
            service.advance(nav_row)  # Reconcile leg 2 arrival
            rover.stamp = 4_800_000_000
            service.advance(nav_row)  # Finalize SUCCEEDED

            self.assertEqual(nav_row["status"], "SUCCEEDED")
            self.assertEqual(nav_row["phase"], "ARRIVED")
            self.assertEqual([s["status"] for s in nav_row["evidence"]["tour_stops"]], ["arrived", "arrived"])


if __name__ == "__main__":
    unittest.main()
