"""SDD-066 unit & contract tests for LLM topological loop/coverage reasoning, DSH winding verification, and ROAM session integration."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import planning
from exploration.survey_session import Survey
from model_provider.structured import current_schema, matches
from navigation.topological_patrol import (
    TOPOLOGY_PATROL_SCHEMA,
    compute_winding_metrics,
    is_topological_patrol_query,
    plan_topological_patrol,
    solve_topological_patrol_deterministic,
    verify_topological_plan,
)


def _sample_campus_graph():
    tour = json.loads((ROOT / "scene/campus_large/navigation/campus-full-tour.json").read_bytes())
    nodes = {
        "teaching_lobby": [0.0, 0.0],
        "teaching_door": [2.0, 0.0],
        "teaching_exit": [3.5, 0.0],
        "plaza": [15.0, -3.5],
        "terrace": [12.0, -13.0],
        "east_plaza": [18.0, -14.0],
        "garden_walk": [28.0, -8.0],
        "east_green": [-12.0, -22.0],
        "faculty_walk": [-15.0, -16.0],
        "track_gate": [-218.06, 17.21],
        "street_join": [45.0, 12.0],
        "mekelweg_bend": [54.0, 22.0],
        "mekelweg": [62.0, 25.0],
        **{k: list(v) for k, v in tour["walk"]["extra_nodes"].items()},
    }
    base_edges = [
        {"from": "teaching_lobby", "to": "teaching_door", "surface": "paved", "width_m": 2.2},
        {"from": "teaching_door", "to": "teaching_exit", "surface": "paved", "width_m": 2.2},
        {"from": "plaza", "to": "terrace", "surface": "paved", "width_m": 4.0},
        {"from": "terrace", "to": "faculty_walk", "surface": "paved", "width_m": 4.0},
        {"from": "east_plaza", "to": "garden_walk", "surface": "paved", "width_m": 3.5},
        {"from": "street_join", "to": "mekelweg_bend", "surface": "survey_footpath", "width_m": 3.0},
        {"from": "mekelweg_bend", "to": "mekelweg", "surface": "survey_footpath", "width_m": 3.0},
        *deepcopy(tour["walk"]["extra_links"]),
    ]
    labels = {
        "teaching_lobby": "教学楼门厅",
        "plaza": "校园前广场",
        "terrace": "校园前广场南侧露台",
        "faculty_walk": "院系南侧步道",
        "garden_walk": "东侧花园步道",
        "track_gate": "八道运动场入口",
        **deepcopy(tour["node_labels"]),
    }
    return {
        "nodes": nodes,
        "node_labels": labels,
        "edges": base_edges,
        "structures": deepcopy(tour["structures"]),
        "bidirectional": True,
    }


class TopologicalPatrolTest(unittest.TestCase):
    def test_local_default_is_opt_in_and_times_out_to_graph(self):
        body = {"query": "从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅",
                "walk_graph": _sample_campus_graph()}
        with patch.dict("os.environ", {}, clear=True), patch(
                "navigation.topological_patrol.urlopen", side_effect=TimeoutError) as send:
            self.assertEqual(plan_topological_patrol(body)["engine"], "deterministic_graph")
            send.assert_not_called()
            reply = plan_topological_patrol({**body, "llm_url": "http://adapter"})
            send.assert_called_once()
            request = json.loads(send.call_args.args[0].data)
            self.assertEqual(request["model"], "qwen3:1.7b")
            self.assertIs(request["think"], False)
            self.assertEqual(reply["engine"], "fallback_from_llm(qwen3:1.7b)")
            self.assertFalse(reply["llm_verified"])

    def test_ac1_schema_matches_model_provider_structured_vocabulary(self):
        self.assertTrue(current_schema(TOPOLOGY_PATROL_SCHEMA))
        sample = {
            "intent": "perimeter_loop",
            "target_structure": "building.teaching",
            "winding": "clockwise",
            "ordered_nodes": ["plaza_west_join", "terrace", "teaching_sw", "teaching_nw", "plaza_west_join"],
            "return_to_origin": True,
            "rationale": "顺时针环绕教学楼一周并返回起点",
        }
        self.assertTrue(matches(sample, TOPOLOGY_PATROL_SCHEMA, [65536]))

    def test_ac1_clockwise_vs_counter_clockwise_teaching_and_stadium_loops(self):
        wg = _sample_campus_graph()
        cw = solve_topological_patrol_deterministic(
            query="从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅",
            walk_graph=wg,
            structures=wg["structures"],
            start_xy=[0.0, 0.0],
            min_steppable=0.70,
        )
        self.assertEqual(cw["state"], "resolved")
        ver_cw = cw["verification"]
        self.assertEqual(ver_cw["winding"], "clockwise")
        self.assertLessEqual(ver_cw["winding_deg"], -355.0)
        self.assertGreaterEqual(ver_cw["enclosed_area_m2"], 1350.0)
        self.assertEqual(ver_cw["ordered_nodes"][0], "teaching_lobby")
        self.assertEqual(ver_cw["ordered_nodes"][-1], "teaching_lobby")

        ccw = solve_topological_patrol_deterministic(
            query="逆时针绕着教学楼转一圈",
            walk_graph=wg,
            structures=wg["structures"],
            start_xy=[8.2, 0.0],
            min_steppable=0.70,
        )
        self.assertEqual(ccw["state"], "resolved")
        ver_ccw = ccw["verification"]
        self.assertEqual(ver_ccw["winding"], "counter_clockwise")
        self.assertGreaterEqual(ver_ccw["winding_deg"], 355.0)
        self.assertGreaterEqual(ver_ccw["enclosed_area_m2"], 1350.0)
        self.assertEqual(ver_ccw["ordered_nodes"][0], ver_ccw["ordered_nodes"][-1])

        stadium = solve_topological_patrol_deterministic(
            query="逆时针绕着八道运动场跑一圈",
            walk_graph=wg,
            structures=wg["structures"],
            start_xy=[-218.06, 17.21],
            min_steppable=0.70,
        )
        self.assertEqual(stadium["state"], "resolved")
        ver_st = stadium["verification"]
        self.assertEqual(ver_st["winding"], "counter_clockwise")
        self.assertGreaterEqual(ver_st["winding_deg"], 355.0)
        self.assertGreaterEqual(ver_st["enclosed_area_m2"], 11000.0)
        self.assertEqual(ver_st["ordered_nodes"][0], "track_south")
        self.assertEqual(ver_st["ordered_nodes"][-1], "track_south")
        # Verify every stadium track node sits strictly on the 8-lane rubber running surface (36.50m < r < 46.26m on bends)
        c20, s20 = math.cos(math.radians(20.0)), math.sin(math.radians(20.0))
        for nid in ver_st["ordered_nodes"]:
            wx, wy = wg["nodes"][nid]
            dx, dy = wx - (-234.0), wy - 61.0
            lx = c20 * dx + s20 * dy
            ly = -s20 * dx + c20 * dy
            clamped_x = min(42.195, max(-42.195, lx))
            radial = math.hypot(lx - clamped_x, ly)
            self.assertGreater(radial, 37.5, f"{nid} too close to inner kerb")
            self.assertLess(radial, 45.5, f"{nid} too close to outer fence")

    def test_ac1_zone_coverage_and_dsh_interception_of_hallucinations_and_curb_steps(self):
        wg = _sample_campus_graph()
        cov = plan_topological_patrol({
            "query": "遍历巡检前广场园区",
            "walk_graph": wg,
            "pose": [15.0, -3.5],
            "locomotion_profile": "lingao_wheeled",
            "llm_url": "",
        })
        self.assertEqual(cov["state"], "resolved")
        self.assertEqual(cov["intent"], "zone_coverage")
        for req_node in ("plaza", "terrace", "east_plaza", "garden_walk", "faculty_walk"):
            self.assertIn(req_node, cov["ordered_nodes"])

        # Out-and-back polyline has 0 deg winding and 0 area -> must be rejected as fake loop
        fake_metrics = compute_winding_metrics([[45, 12], [54, 22], [62, 25], [54, 22], [45, 12]], [62.0, 34.0])
        self.assertAlmostEqual(fake_metrics["winding_deg"], 0.0, places=2)
        self.assertAlmostEqual(fake_metrics["enclosed_area_m2"], 0.0, places=2)

        tower_struct = next(s for s in wg["structures"] if s["id"] == "building.ewi_tower")
        rej_fake = verify_topological_plan(
            {"ordered_nodes": ["street_join", "mekelweg_bend", "mekelweg", "mekelweg_bend", "street_join"]},
            walk_graph=wg,
            target_structure=tower_struct,
            min_steppable=0.70,
            requested_intent="perimeter_loop",
        )
        self.assertFalse(rej_fake["admitted"])
        self.assertEqual(rej_fake["reason"], "loop_does_not_enclose_structure")

        # Hallucinated node and reversed winding must both be rejected by DSH verifier
        teach_struct = next(s for s in wg["structures"] if s["id"] == "building.teaching")
        rej_ghost = verify_topological_plan(
            {"ordered_nodes": ["plaza_west_join", "hallucinated_roof_bridge", "plaza_west_join"]},
            walk_graph=wg,
            target_structure=teach_struct,
        )
        self.assertFalse(rej_ghost["admitted"])
        self.assertIn("unknown_topology_node", rej_ghost["reason"])

        rej_wrong_dir = verify_topological_plan(
            {
                "ordered_nodes": [
                    "plaza_west_join", "plaza_north_west", "teaching_north", "teaching_nw",
                    "teaching_sw", "faculty_walk", "terrace", "plaza", "plaza_west_join",
                ]
            },
            walk_graph=wg,
            target_structure=teach_struct,
            requested_winding="clockwise",
        )
        self.assertFalse(rej_wrong_dir["admitted"])
        self.assertIn("winding_mismatch", rej_wrong_dir["reason"])

        # Wheeled vs quadruped steppable disconnection on northern curb step
        wg_curb = deepcopy(wg)
        for edge in wg_curb["edges"]:
            if {edge["from"], edge["to"]} == {"teaching_nw", "teaching_north"}:
                edge["surface"] = "curb_step"
        wheeled_res = plan_topological_patrol({
            "query": "顺时针绕着教学楼转一圈",
            "walk_graph": wg_curb,
            "pose": [8.2, 0.0],
            "locomotion_profile": "lingao_wheeled",
            "llm_url": "",
        })
        self.assertEqual(wheeled_res["state"], "blocked")
        self.assertEqual(wheeled_res["boundary_kind"], "topology_loop_disconnected")

        quad_res = plan_topological_patrol({
            "query": "顺时针绕着教学楼转一圈",
            "walk_graph": wg_curb,
            "pose": [8.2, 0.0],
            "locomotion_profile": "quadruped_legged",
            "llm_url": "",
        })
        self.assertEqual(quad_res["state"], "resolved")
        self.assertEqual(quad_res["winding"], "clockwise")

    def test_ac6_open_arc_and_double_loop_are_not_one_loop(self):
        # SDD-066 AC-6: the winding certificate is defined only on closed walks and "one loop" means |w| == 1.
        nodes = {f"n{k}": [10.0 * math.cos(math.radians(20 * k)), 10.0 * math.sin(math.radians(20 * k))] for k in range(17)}
        ids = [f"n{k}" for k in range(17)]  # open 320 deg arc, endpoints 6.84 m apart
        edges = [{"from": ids[i], "to": ids[i + 1], "surface": "paved", "width_m": 3.0} for i in range(16)]
        open_arc = verify_topological_plan(
            {"ordered_nodes": ids},
            walk_graph={"nodes": nodes, "edges": edges, "bidirectional": True},
            target_structure={"id": "b", "center": [0.0, 0.0]},
        )
        self.assertFalse(open_arc["admitted"])
        self.assertEqual(open_arc["reason"], "loop_not_closed")

        ring_nodes = {f"m{k}": [10.0 * math.cos(math.radians(30 * k)), 10.0 * math.sin(math.radians(30 * k))] for k in range(12)}
        ring_edges = [{"from": f"m{k}", "to": f"m{(k + 1) % 12}", "surface": "paved", "width_m": 3.0} for k in range(12)]
        ring_graph = {"nodes": ring_nodes, "edges": ring_edges, "bidirectional": True}
        double = verify_topological_plan(
            {"ordered_nodes": [f"m{k % 12}" for k in range(25)]},
            walk_graph=ring_graph,
            target_structure={"id": "b", "center": [0.0, 0.0]},
        )
        self.assertFalse(double["admitted"])
        self.assertEqual(double["reason"], "loop_winds_more_than_once")

        single = verify_topological_plan(
            {"ordered_nodes": [f"m{k % 12}" for k in range(13)]},
            walk_graph=ring_graph,
            target_structure={"id": "b", "center": [0.0, 0.0]},
        )
        self.assertTrue(single["admitted"])
        self.assertAlmostEqual(abs(single["winding_deg"]), 360.0, places=1)
        self.assertAlmostEqual(single["route_winding_deg"], single["winding_deg"], places=1)

    def test_ac7_net_winding_one_is_not_enough_for_one_simple_loop(self):
        # SDD-066 AC-7: net winding +360 deg can hide extra traversals or a self-intersecting ring.
        target = {"id": "b", "center": [0.0, 0.0]}
        sq = {"s0": [-10.0, -10.0], "s1": [10.0, -10.0], "s2": [10.0, 10.0], "s3": [-10.0, 10.0]}
        sq_graph = {
            "nodes": sq,
            "edges": [{"from": f"s{k}", "to": f"s{(k + 1) % 4}", "surface": "paved", "width_m": 3.0} for k in range(4)],
            "bidirectional": True,
        }
        # forward twice, then backward once: ring and full-route net turn are both +360 deg
        fwd2_back1 = [f"s{k % 4}" for k in range(9)] + ["s3", "s2", "s1", "s0"]
        rej = verify_topological_plan({"ordered_nodes": fwd2_back1}, walk_graph=sq_graph, target_structure=target)
        self.assertFalse(rej["admitted"])
        self.assertEqual(rej["reason"], "loop_repeats_ring_edges")
        self.assertAlmostEqual(rej["route_winding_deg"], 360.0, places=1)

        # four distinct nodes forming a self-intersecting quadrilateral: +360 deg, signed area +80 m^2
        bow = {"q0": [-12.0, -12.0], "q1": [-12.0, -8.0], "q2": [-4.0, -12.0], "q3": [8.0, 12.0]}
        bow_graph = {
            "nodes": bow,
            "edges": [{"from": f"q{k}", "to": f"q{(k + 1) % 4}", "surface": "paved", "width_m": 3.0} for k in range(4)],
            "bidirectional": True,
        }
        metrics = compute_winding_metrics([bow[n] for n in ("q0", "q1", "q2", "q3", "q0")], [0.0, 0.0])
        self.assertAlmostEqual(metrics["winding_deg"], 360.0, places=1)
        self.assertGreater(metrics["signed_area_m2"], 40.0)
        rej_bow = verify_topological_plan(
            {"ordered_nodes": ["q0", "q1", "q2", "q3", "q0"]}, walk_graph=bow_graph, target_structure=target,
        )
        self.assertFalse(rej_bow["admitted"])
        self.assertEqual(rej_bow["reason"], "loop_self_intersecting")

        # control: the same square walked exactly once is admitted and its dispatched stops are re-certified
        ok = verify_topological_plan(
            {"ordered_nodes": ["s0", "s1", "s2", "s3", "s0"]}, walk_graph=sq_graph, target_structure=target,
        )
        self.assertTrue(ok["admitted"])
        self.assertEqual(ok["loop_certificate"], "closed_simple_single_loop.v2")
        self.assertAlmostEqual(ok["dispatched_winding_deg"], 360.0, places=1)

    def test_ac2_planner_routing_and_survey_session_with_mock_llm_provider(self):
        tool = json.loads((ROOT / "scene/campus_large/navigation/tools/navigate-survey-place.json").read_bytes())
        self.assertEqual(tool["version"], "6.2")
        self.assertIs(tool["accepts_entity_binding"], True)
        for text in (
            "从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅",
            "逆时针绕着八道运动场跑一圈",
            "绕着东门街区塔楼转一圈",
            "遍历巡检前广场园区",
        ):
            self.assertTrue(is_topological_patrol_query(text), text)
            steps = planning.local_plan(text, {"navigate_survey_place": tool})
            self.assertEqual(steps, [{"tool": "navigate_survey_place", "args": {"place": planning.normalized(text)}}])

        # Spin up a local mock model-provider HTTP server simulating deepseek-flash JSON responses
        class MockLLMHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(length))
                user_msg = json.loads(req["messages"][-1]["content"])
                instr = user_msg["user_instruction"]
                if "塔楼" in instr:
                    # Simulate LLM attempting a fake out-and-back walk so DSH gate must block it!
                    llm_obj = {
                        "intent": "perimeter_loop",
                        "target_structure": "building.ewi_tower",
                        "winding": "clockwise",
                        "ordered_nodes": ["street_join", "mekelweg_bend", "mekelweg", "mekelweg_bend", "street_join"],
                        "return_to_origin": False,
                        "rationale": "沿街口往返",
                    }
                else:
                    llm_obj = {
                        "intent": "perimeter_loop",
                        "target_structure": "building.teaching",
                        "winding": "clockwise",
                        "ordered_nodes": [
                            "teaching_lobby", "plaza_west_join", "plaza", "terrace", "faculty_walk",
                            "teaching_sw", "teaching_nw", "teaching_north", "plaza_north_west",
                            "plaza_west_join", "teaching_lobby",
                        ],
                        "return_to_origin": True,
                        "rationale": "从门厅东出至前导步道，按东-南-西-北顺时针包围教学楼一周后回门厅",
                    }
                out = json.dumps({
                    "model": req["model"],
                    "done": True,
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(llm_obj, ensure_ascii=False)},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):
                pass

        wg = _sample_campus_graph()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockLLMHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        llm_url = f"http://127.0.0.1:{port}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                state_file = tmp_path / "sessions.json"
                map_ref = {"id": "campus-full-walk", "frame": "odom", "revision": "d" * 64, "digest": "d" * 64}
                grid = {
                    "width": 60,
                    "height": 40,
                    "resolution": 2.0,
                    "origin": [-60.0, -30.0, 0.0],
                    "frame": "odom",
                    "cells": [0] * 2400,
                }
                corridor_subgrid = {
                    "width": 60,
                    "height": 40,
                    "resolution": 0.25,
                    "origin": [-5.0, -5.0, 0.0],
                    "frame": "odom",
                    "cells": [0] * 2400,
                }
                semantic = [
                    {"entity_id": "lobby", "name": "教学楼门厅", "aliases": [], "entrance_pose": [0.0, 0.0, 0.0],
                     "anchor": [0.0, 0.0], "frame": "odom", "environment": "indoor", "zone": "lobby",
                     "zone_label": "门厅", "state": "confirmed", "source_kind": "simulation_layout_node"},
                ]
                publication = {
                    "status": "ok",
                    "map_ref": map_ref,
                    "grid": grid,
                    "semantic": semantic,
                    "manifest": {"corridor_graph": True, "walk_graph": wg, "structures": wg["structures"]},
                    "avoid": [],
                }
                state_file.write_text(json.dumps({
                    "campus-full-walk": {
                        "id": "campus-full-walk", "kind": "map_import", "text": "底图", "status": "SUCCEEDED",
                        "phase": "MAP_PUBLISHED", "events": [], "map_ref": map_ref,
                        "area": [-60.0, -30.0, 80.0, 50.0], "grid": deepcopy(grid),
                        "coverage": {"known": 2400, "total": 2400, "unknown": 0},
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
                            "stamp": 2000,
                            "scan_stamp_ns": 2000,
                            "pose_stamp_ns": 2000,
                            "grid": {"width": 40, "height": 40, "resolution": 0.25, "origin": [-5.0, -5.0, 0.0], "frame": "odom", "cells": [0] * 1600},
                            "pose": {"x": 0.0, "y": 0.0, "yaw": 0.0, "frame": "odom", "speed": 0.0, "yaw_rate": 0.0},
                            "scan_m": 5.0,
                        }

                    def dispatch_path(self, op, pts):
                        dispatched.append((op, pts))
                        return type("Reply", (), {"accepted": True, "detail": ""})()

                cfg = {
                    "robot_id": "edge-rover",
                    "calibration_id": "sdd058.sim.fixture",
                    "radius": 0.30,
                    "clearance_margin_m": 0.55,
                    "max_step": 0.65,
                    "execution_mode": "continuous_path",
                    "observed_prefix": True,
                    "allow_live_window": True,
                    "max_goals": 100,
                    "timeout_s": 600,
                    "navigation_map_id": "campus-full-walk",
                    "locomotion_profile": "lingao_wheeled",
                    "area": {"aliases": ["校园"], "bounds": [-60.0, -30.0, 80.0, 50.0]},
                }
                survey = Survey(DummyRover(), cfg, state_file, tmp_path, "http://agent:8090")
                from exploration.survey_route import route

                def fake_service(row, name, body):
                    row["bindings"][name] = {"plugin_id": name, "version": "1.0.0", "binding": "e" * 64}
                    if name == "map.load":
                        if "corridor_bounds" in body:
                            return {"status": "ok", "map_ref": map_ref, "corridor_grid": deepcopy(corridor_subgrid)}
                        return deepcopy(publication)
                    if name == "planning.topological_patrol":
                        return plan_topological_patrol({**body, "llm_url": llm_url, "llm_model": "deepseek-flash"})
                    if name == "planning.survey_route":
                        return route(body)
                    raise AssertionError(f"unexpected service {name}")

                with patch.object(survey, "service", side_effect=fake_service):
                    # 1. Disconnected building -> zero motion BLOCKED even though LLM hallucinated a fake walk
                    row_blk = survey.create(
                        "t-tower", "t-tower/step/1", "绕着东门街区塔楼转一圈",
                        {"task_id": "t-tower", "parent_event_id": "e1"}, "navigate", "绕着东门街区塔楼转一圈", "5",
                    )
                    survey.advance(row_blk)
                    self.assertEqual(row_blk["status"], "BLOCKED")
                    self.assertEqual(dispatched, [])
                    diag = survey.show("t-tower")["mission"]["diagnosis"]
                    self.assertEqual(diag["boundary_kind"], "topology_loop_disconnected")

                    # 2. Connected Teaching Building clockwise loop -> LLM verified & ROAM continuous path dispatched
                    q_loop = "从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅"
                    row_ok = survey.create(
                        "t-teach", "t-teach/step/1", q_loop,
                        {"task_id": "t-teach", "parent_event_id": "e2"}, "navigate", q_loop, "5",
                    )
                    survey.advance(row_ok)
                    self.assertEqual(row_ok["status"], "RUNNING")
                    self.assertEqual(len(dispatched), 1)
                    shown = survey.show("t-teach")["mission"]
                    tp = shown["long_horizon"]["topology_plan"]
                    self.assertEqual(tp["engine"], "deepseek-flash")
                    self.assertTrue(tp["llm_verified"])
                    self.assertEqual(tp["winding"], "clockwise")
                    # Redundant 0-meter start stop pruned so first stop is plaza_west_join and last stop returns to teaching_lobby
                    self.assertEqual(shown["long_horizon"]["tour_stops"][0]["node_id"], "plaza_west_join")
                    self.assertEqual(shown["long_horizon"]["tour_stops"][-1]["node_id"], "teaching_lobby")
                    self.assertGreater(shown["long_horizon"]["planned_total_m"], 150.0)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
