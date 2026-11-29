"""SDD-064 tests for LingAo/quadruped dual-locomotion semantics, rolling perception grid, multi-stop relay, and boundary diagnosis."""
from copy import deepcopy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import planning
from edge_contracts.semantic_costmap import (
    LOCOMOTION_PROFILES,
    conditional_preference_cost,
    monotonic_cell_admitted,
    synthesize_semantic_field,
    validate_semantic_layers,
    validate_semantic_prior,
)
from exploration.corridor_review import review_corridor
from exploration.survey_route import route
from exploration.survey_session import (
    Survey,
    _append_bounded_trail,
    _parse_tour_queries,
    _topological_walk_route,
)


class RollingGridStub:
    """Pure-Python replica of perception.node.Grid rolling logic without requiring rclpy on host."""

    def _make_grid(self):
        # Load Grid class AST directly from perception/node.py so we test the exact production implementation
        import ast
        src = (ROOT / "perception/node.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        grid_cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Grid")
        mod = ast.Module(body=[grid_cls], type_ignores=[])
        ns = {"math": math}
        exec(compile(mod, str(ROOT / "perception/node.py"), "exec"), ns)
        return ns["Grid"]


class CampusLongHorizonTest(unittest.TestCase):
    def test_ac1_lingao_vs_quadruped_steppable_semantics_and_live_window_route(self):
        self.assertIn("lingao_wheeled", LOCOMOTION_PROFILES)
        self.assertIn("quadruped_legged", LOCOMOTION_PROFILES)
        lingao = LOCOMOTION_PROFILES["lingao_wheeled"]
        go1 = LOCOMOTION_PROFILES["quadruped_legged"]
        self.assertGreaterEqual(lingao["min_steppable"], 0.70)
        self.assertLessEqual(go1["min_steppable"], 0.35)

        # Validate LingAo LAUGV-50C and Go1 JSON profiles on disk
        lingao_file = json.loads((ROOT / "scene/campus_large/navigation/lingao-laugv50c-footprint.json").read_bytes())
        self.assertEqual(lingao_file["kinematics"], "differential_drive")
        self.assertAlmostEqual(lingao_file["front_m"] + lingao_file["rear_m"], 0.702, places=3)
        self.assertAlmostEqual(lingao_file["left_m"] + lingao_file["right_m"], 0.496, places=3)

        # Native dynamic_clear receipt from LingAo LAUGV-50C footprint must be admitted by corridor_review
        native_receipt = review_corridor({
            "native": {
                "footprint_ref": "lingao.laugv50c.4wd_diff_drive",
                "clearance_m": 0.837,
                "dynamic_clear_samples": 4,
                "dynamic_recheck": {
                    "mode": "stationary_exterior",
                    "corridor_clear": True,
                    "stationary": True,
                    "tracks_clear": True,
                    "scan_stamp_ns": 1_000_000_000,
                    "odom_stamp_ns": 1_000_050_000,
                    "dwell_ns": 320_000_000,
                },
            }
        })
        self.assertEqual(native_receipt["result"], "clear")

        vocab = validate_semantic_prior({
            "paved_walkway": {"risk": 0.06, "traversable": 0.98, "preferred": 0.90, "steppable": 1.00},
            "curb_step": {"risk": 0.25, "traversable": 0.85, "preferred": 0.35, "steppable": 0.48},
        })
        self.assertEqual(vocab["curb_step"]["steppable"], 0.48)
        field = synthesize_semantic_field(
            [{"paved_walkway": 9.0, "curb_step": -6.0}, {"paved_walkway": -6.0, "curb_step": 9.0}],
            vocab,
            temperature=0.5,
        )
        self.assertIn("steppable", field)
        self.assertGreater(field["steppable"][0], 0.98)
        self.assertAlmostEqual(field["steppable"][1], 0.48, places=2)

        # Monotonic veto: geometric obstacle is never admitted for either wheeled or quadruped
        self.assertFalse(monotonic_cell_admitted(False, risk=0.0, traversable=1.0, steppable=1.0, min_steppable=0.35))
        # Curb step (steppable=0.48) is blocked for LingAo wheeled (min=0.70) yet admitted for Go1 quadruped (min=0.35)
        self.assertFalse(monotonic_cell_admitted(True, risk=0.25, traversable=0.85, steppable=0.48, min_steppable=lingao["min_steppable"]))
        self.assertTrue(monotonic_cell_admitted(True, risk=0.25, traversable=0.85, steppable=0.48, min_steppable=go1["min_steppable"]))
        self.assertGreater(
            conditional_preference_cost(risk=0.2, preferred=0.8, robot_preferred=0.8, steppable=0.75, steppable_weight=3.0),
            conditional_preference_cost(risk=0.2, preferred=0.8, robot_preferred=0.8, steppable=1.0, steppable_weight=3.0),
        )

        # Corridor subgrid (40x20 at 0.15m = 6m x 3m at x in [-100, -94]) paired with rolling local live_grid at [-102, -2]
        w, h, res = 40, 20, 0.15
        pub_cells = [0 if 2 <= (i % w) < w - 2 and 2 <= (i // w) < h - 2 else 100 for i in range(w * h)]
        pub_grid = {"width": w, "height": h, "resolution": res, "origin": [-100.0, -1.5, 0.0], "frame": "odom", "cells": pub_cells}
        # Rolling local grid covers only [-101.0, -2.0] .. [-97.0, +2.0] (first half of corridor)
        lw = 40
        live_cells = [0] * (lw * lw)
        live_grid = {"width": lw, "height": lw, "resolution": 0.10, "origin": [-101.0, -2.0, 0.0], "frame": "odom", "cells": live_cells}
        step_band = [0.48 if 16 <= (i % w) <= 22 else 1.0 for i in range(w * h)]
        base_layers = {
            "stamp_ns": 1000, "valid_until_ns": 9000, "source_ref": "a" * 64,
            "risk": [0.08] * (w * h), "traversable": [0.95] * (w * h), "preferred": [0.85] * (w * h),
            "steppable": step_band,
        }
        wheeled_plan = route({
            "published_grid": pub_grid,
            "live_grid": live_grid,
            "pose": [-99.2, 0.0],
            "goal": [-94.8, 0.0],
            "bounds": [-105.0, -5.0, -90.0, 5.0],
            "footprint_radius": 0.25,
            "max_step": 0.65,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
            "allow_live_window": True,
            "semantic_layers": {**base_layers, "locomotion_profile": "lingao_wheeled"},
            "stamp_ns": 2000,
        })
        self.assertEqual(wheeled_plan["state"], "PARTIAL")

        quad_plan = route({
            "published_grid": pub_grid,
            "live_grid": live_grid,
            "pose": [-99.2, 0.0],
            "goal": [-94.8, 0.0],
            "bounds": [-105.0, -5.0, -90.0, 5.0],
            "footprint_radius": 0.25,
            "max_step": 0.65,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
            "allow_live_window": True,
            "semantic_layers": {**base_layers, "locomotion_profile": "quadruped_legged"},
            "stamp_ns": 2000,
        })
        self.assertEqual(quad_plan["state"], "WAYPOINT")
        # Observed prefix stops at rolling live_grid eastern edge (~ -97.0m), while global_path reaches -94.8m
        self.assertEqual(quad_plan["global_path"][-1], [-94.8, 0.0])
        self.assertLess(quad_plan["through_points"][-1][0], -96.9)

    def test_ac1_rolling_perception_grid_recenters_across_hundreds_of_meters(self):
        GridCls = RollingGridStub()._make_grid()
        g = GridCls(100, 0.10, (-5.0, -5.0))
        # Mark a known obstacle at (-1.05, 0.05)
        cx, cy = g.cell(-1.05, 0.05)
        g.score[cy * g.size + cx] = 3
        g.data[cy * g.size + cx] = 100
        self.assertFalse(g.recenter_if_needed(1.0, 0.5))
        # Move past 30% of 10m span (> 3.0m from center 0,0) -> triggers shift while keeping (-1.05, 0.05)
        self.assertTrue(g.recenter_if_needed(-3.6, 0.0))
        nx, ny = g.cell(-1.05, 0.05)
        self.assertTrue(0 <= nx < g.size and 0 <= ny < g.size)
        self.assertEqual(g.data[ny * g.size + nx], 100)
        # Travel 220 meters west across the campus: memory size stays strictly constant
        for pos_x in (-25.0, -80.0, -160.0, -220.0):
            g.recenter_if_needed(pos_x, 7.5)
            self.assertEqual(len(g.data), 10000)
            px_cell, py_cell = g.cell(pos_x, 7.5)
            self.assertTrue(40 <= px_cell <= 60 and 40 <= py_cell <= 60)

    def test_ac2_multi_stop_parsing_topological_relay_and_bounded_trail(self):
        stops = _parse_tour_queries("校园前广场、前广场南侧露台，再去球场西向步道 -> 最后返回教学楼门厅")
        self.assertEqual(stops, ["校园前广场", "前广场南侧露台", "球场西向步道", "教学楼门厅"])

        tool = json.loads((ROOT / "scene/campus_large/navigation/tools/navigate-survey-place.json").read_bytes())
        steps = planning.local_plan(
            "从教学楼门厅出发，依次前往校园前广场、球场西向步道、八道运动场入口",
            {"navigate_survey_place": tool},
        )
        self.assertEqual(steps, [{
            "tool": "navigate_survey_place",
            "args": {"place": "校园前广场、球场西向步道、八道运动场入口"},
        }])

        walk_graph = {
            "nodes": {
                "lobby": [0.0, 0.0],
                "exit": [3.3, 0.0],
                "plaza": [11.5, 0.0],
                "faculty": [-15.0, -16.0],
                "court": [-54.0, -15.0],
                "curb_shortcut": [-25.0, 10.0],
            },
            "edges": [
                {"from": "lobby", "to": "exit", "surface": "paved"},
                {"from": "exit", "to": "plaza", "surface": "paved"},
                {"from": "plaza", "to": "faculty", "surface": "paved"},
                {"from": "faculty", "to": "court", "surface": "paved"},
                {"from": "lobby", "to": "curb_shortcut", "surface": "curb_step"},
            ],
        }
        segs, total_m, _ = _topological_walk_route(walk_graph, [0.0, 0.0], [-54.0, -15.0], min_steppable=0.70)
        self.assertIsNotNone(segs)
        self.assertGreater(total_m, 75.0)
        prev_pt = [0.0, 0.0]
        for wp, _ in segs:
            self.assertLessEqual(math.dist(prev_pt, wp), 17.6)
            self.assertGreater(math.dist(prev_pt, wp), 0.25, "must never emit duplicate zero-length legs at graph nodes")
            prev_pt = wp
        self.assertEqual(segs[-1][0], [-54.0, -15.0])

        # Curb-only destination is vetoed for wheeled (0.70) and admitted for quadruped (0.35)
        blocked_segs, _, rej = _topological_walk_route(walk_graph, [0.0, 0.0], [-25.0, 10.0], min_steppable=0.70)
        self.assertIsNone(blocked_segs)
        self.assertIn("curb_step", rej)
        quad_segs, _, _ = _topological_walk_route(walk_graph, [0.0, 0.0], [-25.0, 10.0], min_steppable=0.35)
        self.assertIsNotNone(quad_segs)

        # Trail downsampling preserves exact origin and final point across 500 m (10,000 samples)
        trail = []
        traveled = 0.0
        for i in range(10000):
            traveled += _append_bounded_trail(trail, [i * 0.05, 0.0], max_points=2400)
        self.assertLessEqual(len(trail), 2400)
        self.assertEqual(trail[0], [0.0, 0.0])
        self.assertEqual(trail[-1], [9999 * 0.05, 0.0])
        self.assertAlmostEqual(traveled, 9999 * 0.05, places=2)

    def test_ac3_boundary_diagnosis_blocks_with_zero_motion_on_ambiguous_unknown_and_terrain_veto(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            state_file = tmp_path / "sessions.json"
            map_ref = {"id": "campus-full-walk", "frame": "odom", "revision": "b" * 64, "digest": "b" * 64}
            grid = {"width": 20, "height": 20, "resolution": 1.0, "origin": [-10.0, -10.0, 0.0], "frame": "odom", "cells": [0] * 400}
            semantic = [
                {"entity_id": "lobby", "name": "教学楼门厅", "aliases": ["等候点"], "entrance_pose": [0.0, 0.0, 0.0],
                 "anchor": [0.0, 0.0], "frame": "odom", "environment": "indoor", "zone": "lobby", "zone_label": "门厅",
                 "state": "confirmed", "source_kind": "simulation_layout_node"},
                {"entity_id": "wait-n", "name": "教学楼门外北侧等候点", "aliases": ["等候点"], "entrance_pose": [3.3, 0.85, 0.0],
                 "anchor": [3.3, 0.85], "frame": "odom", "environment": "outdoor", "zone": "entry", "zone_label": "门外",
                 "state": "confirmed", "source_kind": "simulation_site_annotation"},
                {"entity_id": "steep-hill", "name": "陡坡台阶看台", "aliases": [], "entrance_pose": [6.0, 6.0, 0.0],
                 "anchor": [6.0, 6.0], "frame": "odom", "environment": "outdoor", "zone": "hill", "zone_label": "看台",
                 "state": "confirmed", "source_kind": "simulation_site_annotation"},
            ]
            walk_graph = {
                "nodes": {"lobby": [0.0, 0.0], "hill": [6.0, 6.0]},
                "edges": [{"from": "lobby", "to": "hill", "surface": "curb_step"}],
            }
            publication = {
                "status": "ok",
                "map_ref": map_ref,
                "grid": grid,
                "semantic": semantic,
                "manifest": {"corridor_graph": True, "walk_graph": walk_graph},
                "avoid": [],
            }
            state_file.write_text(json.dumps({
                "campus-full-walk": {
                    "id": "campus-full-walk", "kind": "map_import", "text": "底图", "status": "SUCCEEDED",
                    "phase": "MAP_PUBLISHED", "events": [], "map_ref": map_ref, "area": [-10.0, -10.0, 10.0, 10.0],
                    "grid": deepcopy(grid), "coverage": {"known": 400, "total": 400, "unknown": 0},
                    "markers": [{"x": 0.0, "y": 0.0, "label": "教学楼门厅", "status": "confirmed", "entity_id": "lobby"}],
                }
            }), encoding="utf-8")

            dispatched = []

            class DummyRover:
                observation_issue = None
                motion_events = []
                observations = []

                def snapshot(self):
                    return {
                        "stamp": 1000,
                        "scan_stamp_ns": 1000,
                        "pose_stamp_ns": 1000,
                        "grid": deepcopy(grid),
                        "pose": {"x": 0.0, "y": 0.0, "yaw": 0.0, "frame": "odom", "speed": 0.0, "yaw_rate": 0.0},
                        "scan_m": 4.0,
                    }

                def dispatch_path(self, *args):
                    dispatched.append(args)

                def dispatch(self, *args):
                    dispatched.append(args)

            cfg = {
                "robot_id": "edge-rover",
                "calibration_id": "sdd058.sim.fixture",
                "radius": 0.30,
                "clearance_margin_m": 0.55,
                "max_step": 0.65,
                "execution_mode": "continuous_path",
                "max_goals": 50,
                "timeout_s": 600,
                "navigation_map_id": "campus-full-walk",
                "locomotion_profile": "lingao_wheeled",
                "area": {"aliases": ["校园"], "bounds": [-10.0, -10.0, 10.0, 10.0]},
            }
            survey = Survey(DummyRover(), cfg, state_file, tmp_path, "http://agent:8090")
            from exploration.survey_semantic import resolve_place

            def fake_service(row, name, body):
                row["bindings"][name] = {"plugin_id": name, "version": "1", "binding": "c" * 64}
                if name == "map.load":
                    return deepcopy(publication)
                if name == "map.semantic_resolve":
                    return resolve_place(body)
                raise AssertionError(f"unexpected service {name}")

            with patch.object(survey, "service", side_effect=fake_service):
                for task_id, target, expected_kind in (
                    ("t-ambig", "等候点", "ambiguous_place"),
                    ("t-unknown", "校园前广场、火星基地", "unknown_place"),
                    ("t-terrain", "陡坡台阶看台", "locomotion_terrain_boundary"),
                ):
                    row = survey.create(task_id, f"{task_id}/step/1", f"前往{target}", {"task_id": task_id, "parent_event_id": "e1"}, "navigate", target, "3")
                    survey.advance(row)
                    self.assertEqual(row["status"], "BLOCKED")
                    self.assertEqual(dispatched, [], "zero motion commands may be dispatched on boundary rejection")
                    shown = survey.show(task_id)["mission"]
                    self.assertEqual(shown["diagnosis"]["boundary_kind"], expected_kind)
                    self.assertTrue(shown["diagnosis"]["suggestions"])
                    if expected_kind == "ambiguous_place":
                        self.assertEqual(len(shown["diagnosis"]["candidate_commands"]), 2)


if __name__ == "__main__":
    unittest.main()
