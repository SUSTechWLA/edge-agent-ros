"""Unit tests for SDD-082 AC-1: Production scene_graph NL resolution, batch patrol, and skill routing."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from agent import planning
from exploration.survey_providers import MapStore
from exploration.survey_semantic import assess_scene_graph, resolve_place


def _ev(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _make_grid(w: int = 80, h: int = 80, res: float = 0.5) -> dict:
    cells = [0] * (w * h)
    # Outer wall perimeter
    for x in range(w):
        cells[x] = 100
        cells[(h - 1) * w + x] = 100
    for y in range(h):
        cells[y * w] = 100
        cells[y * w + (w - 1)] = 100
    return {"frame": "map", "resolution": res, "width": w, "height": h, "origin": [-20.0, -20.0, 0.0], "cells": cells}


class TestOutdoorSemanticSceneNavigation(unittest.TestCase):
    def _build_outdoor_scene_map(self):
        grid = _make_grid()
        zones = [
            {"zone_id": "zone.plaza", "name": "中心广场区", "environment": "outdoor", "polygon": [[-18, -18], [0, -18], [0, 0], [-18, 0]]},
            {"zone_id": "zone.avenue", "name": "林荫主干道区", "environment": "outdoor", "polygon": [[0, -18], [18, -18], [18, 0], [0, 0]]},
            {"zone_id": "zone.courtyard", "name": "连廊建筑区", "environment": "outdoor", "polygon": [[-18, 0], [18, 0], [18, 18], [-18, 18]]},
        ]
        walk_graph = {
            "nodes": {
                "n_plaza": [-10.0, -10.0],
                "n_mid": [0.0, -10.0],
                "n_avenue": [10.0, -10.0],
                "n_court": [0.0, 10.0],
            },
            "edges": [
                {"from": "n_plaza", "to": "n_mid", "length_m": 10.0},
                {"from": "n_mid", "to": "n_avenue", "length_m": 10.0},
                {"from": "n_mid", "to": "n_court", "length_m": 20.0},
            ],
        }
        obs = []

        def add_two_views(label, cat, pt, p1, p2, ocr=None, aliases=None):
            for idx, (pose, t) in enumerate(((p1, 10.0 + len(obs)), (p2, 11.5 + len(obs)))):
                row = {
                    "frame": "map",
                    "source_id": f"cam.outdoor.{label}.{idx}",
                    "source_kind": "semantic_detector",
                    "label": label,
                    "category": cat,
                    "evidence_ref": _ev(f"{label}:{idx}"),
                    "stamp_s": t,
                    "confidence": 0.92,
                    "point": list(pt),
                    "pose": list(pose),
                    "environment": "outdoor",
                }
                if ocr:
                    row["ocr_text"] = ocr
                if aliases:
                    row["aliases"] = list(aliases)
                obs.append(row)

        add_two_views("1号充电桩", "charging_dock", [-10.0, -10.0], [-11.5, -10.0, 0.0], [-10.0, -11.5, 1.5], ocr="CH-01", aliases=["充电桩"])
        add_two_views("2号充电桩", "charging_dock", [10.0, -10.0], [8.5, -10.0, 0.0], [10.0, -11.5, 1.5], ocr="CH-02", aliases=["充电桩"])
        add_two_views("3号充电桩", "charging_dock", [0.0, 10.0], [-1.5, 10.0, 0.0], [0.0, 8.5, 1.5], ocr="CH-03", aliases=["充电桩"])
        add_two_views("1号消防栓", "fire_hydrant", [-8.0, -8.0], [-9.5, -8.0, 0.0], [-8.0, -9.5, 1.5], ocr="FH-01", aliases=["消防栓"])
        add_two_views("2号消防栓", "fire_hydrant", [8.0, -8.0], [6.5, -8.0, 0.0], [8.0, -9.5, 1.5], ocr="FH-02", aliases=["消防栓"])
        # Inject dynamic pedestrians that MUST be rejected from global map
        add_two_views("行人", "person", [2.0, -8.0], [0.5, -8.0, 0.0], [2.0, -9.5, 1.5])

        assessed = assess_scene_graph({
            "grid": grid,
            "map_id": "outdoor-semantic-test",
            "frame": "map",
            "observations": obs,
            "pose": [-10.0, -10.0],
            "bounds": [-20.0, -20.0, 20.0, 20.0],
            "zones": zones,
            "walk_graph": walk_graph,
        })
        self.assertEqual(len(assessed["rejected_dynamic"]), 2)
        confirmed = [c for c in assessed["candidates"] if c["state"] == "confirmed"]
        self.assertEqual(len(confirmed), 5)
        self.assertTrue(all(c["category"] != "person" for c in confirmed))

        with tempfile.TemporaryDirectory() as td:
            store = MapStore(td)
            pub = store.publish({
                "operation_id": "op-sdd082-pub",
                "map_id": "outdoor-semantic-test",
                "robot_id": "lingao-outdoor-sim",
                "stamp_ns": 1_700_000_000_000_000_000,
                "calibration_id": "cal.sdd082.test",
                "pose_source": "fast_livo2",
                "scan_source": "lingao.fused.scan",
                "state": "complete",
                "reason": "autonomous_semantic_survey",
                "coverage": {"known": 6400, "total": 6400, "unknown": 0},
                "grid": grid,
                "semantic": confirmed,
                "scene_graph": assessed["scene_graph"],
                "walk_graph": walk_graph,
                "corridor_graph": True,
                "bounds": [-20.0, -20.0, 20.0, 20.0],
            })
            loaded = store.load({"map_id": "outdoor-semantic-test", "revision": pub["map_ref"]["revision"]})
            return loaded, walk_graph

    def test_resolve_place_supports_fungible_busy_fallback_batch_and_ambiguity(self):
        loaded, walk_graph = self._build_outdoor_scene_map()
        ref = loaded["map_ref"]
        sg = loaded["scene_graph"]
        semantic = loaded["semantic"]
        selected = semantic[0]
        # Even a single candidate with the same label cannot stand in for a missing explicit ID.
        mixed = dict(selected, entity_id="Door-East")
        for tag,state in (("Door-East","resolved"),("door-east","unknown"),("obs-门-2","unknown")):
            result=resolve_place(dict(map_ref=ref, semantic=[mixed],query=f"{mixed['name']} [#{tag}]"))
            self.assertEqual(result["state"],state)
            if state=="resolved":
                self.assertEqual(result["entity_id"],mixed["entity_id"])

        # 1) Fungible nearest near courtyard -> CH-03
        res_near = resolve_place({
            "map_ref": ref,
            "query": "帮我去最近的充电桩",
            "semantic": semantic,
            "scene_graph": sg,
            "walk_graph": walk_graph,
            "robot_pose": [0.0, 9.0],
        })
        self.assertEqual(res_near["state"], "resolved")
        self.assertEqual(res_near["map_ref"], ref)
        self.assertEqual(res_near["name"], "3号充电桩")
        self.assertFalse(res_near["llm_used"])

        # 2) Busy fallback when CH-03 is occupied -> automatically switches to 2nd nearest (CH-01 or CH-02)
        res_fb = resolve_place({
            "map_ref": ref,
            "query": "帮我去最近的充电桩",
            "semantic": semantic,
            "scene_graph": sg,
            "walk_graph": walk_graph,
            "robot_pose": [8.0, -9.0],
            "unavailable_entity_ids": [res_near["entity_id"]],
        })
        self.assertEqual(res_fb["state"], "resolved")
        self.assertEqual(res_fb["name"], "2号充电桩")

        # 3) Batch coverage inspection -> resolved_set with candidates & entities
        res_batch = resolve_place({
            "map_ref": ref,
            "query": "巡检外场所有消防栓",
            "semantic": semantic,
            "scene_graph": sg,
            "walk_graph": walk_graph,
            "robot_pose": [-9.0, -9.0],
        })
        self.assertEqual(res_batch["state"], "resolved_set")
        self.assertEqual(len(res_batch["entities"]), 2)
        self.assertEqual(len(res_batch["candidates"]), 2)
        self.assertEqual(res_batch["entities"][0]["name"], "1号消防栓")

        # 4) Ambiguous specific entity -> BLOCKED/ambiguous, zero guessing
        res_amb = resolve_place({
            "map_ref": ref,
            "query": "消防栓",
            "semantic": semantic,
            "scene_graph": sg,
            "walk_graph": walk_graph,
            "robot_pose": [0.0, 0.0],
        })
        self.assertEqual(res_amb["state"], "ambiguous")
        self.assertEqual(len(res_amb["candidates"]), 2)

        # 5) Legacy caller without scene_graph still works verbatim
        res_legacy = resolve_place({
            "map_ref": ref,
            "query": "1号充电桩",
            "semantic": semantic,
        })
        self.assertEqual(res_legacy["state"], "resolved")
        self.assertEqual(res_legacy["name"], "1号充电桩")

    def test_semantic_navigation_skill_routes_batch_and_fungible_zero_llm(self):
        import json
        nav = json.loads(Path("capabilities/hardware-autonomy/tools/navigate-survey-place.json").read_text(encoding="utf-8"))
        caps = {"navigate_survey_place": nav}
        llm_calls = []

        def forbid_llm(*_a, **_kw):
            llm_calls.append(1)
            raise AssertionError("LLM must not be called for deterministic semantic navigation skills")

        prov1, steps1 = planning.plan("帮我去最近的充电桩", caps, model_request=forbid_llm, use_skills=True)
        self.assertEqual(prov1, "skill/semantic_navigation@1.5.0")
        self.assertEqual(steps1[0]["tool"], "navigate_survey_place")
        self.assertEqual(steps1[0]["args"], {"place": "最近的充电桩"})

        prov2, steps2 = planning.plan("巡检外场所有消防栓", caps, model_request=forbid_llm, use_skills=True)
        self.assertEqual(prov2, "skill/semantic_navigation@1.5.0")
        self.assertEqual(steps2[0]["tool"], "navigate_survey_place")
        self.assertEqual(steps2[0]["args"], {"place": "巡检外场所有消防栓"})
        self.assertEqual(llm_calls, [])

        # Compound instruction MUST still fall back to LLM (not matched by 0-LLM skill)
        called = []

        def allow_llm(*_a, **_kw):
            called.append(True)
            return {"provider": "mock-llm", "steps": [{"tool": "navigate_survey_place", "args": {"place": "消防栓"}}]}

        with self.assertRaises(AssertionError):
            # forbid_llm proves compound query skips deterministic skill and attempts LLM
            planning.plan(
                "先自主探索建图再巡检外场所有消防栓",
                caps,
                model_profile={"version": "t", "protocol": "http-planner", "url": "http://127.0.0.1:9999/plan"},
                model_request=forbid_llm,
                use_skills=True,
            )
        self.assertEqual(len(llm_calls), 1)

    def test_arbitrary_nl_scene_graph_and_planner_fixes(self):
        import json
        from exploration.survey_session import _parse_tour_queries

        loaded, walk_graph = self._build_outdoor_scene_map()
        ref = loaded["map_ref"]
        sg = loaded["scene_graph"]
        semantic = loaded["semantic"]

        # 1) Numbered entity MUST NOT collide across categories (1号消防栓 != 1号充电桩)
        res_fh1 = resolve_place({
            "map_ref": ref, "query": "1号消防栓", "semantic": semantic,
            "scene_graph": sg, "walk_graph": walk_graph, "robot_pose": [0.0, 0.0],
        })
        self.assertEqual(res_fh1["state"], "resolved")
        self.assertEqual(res_fh1["name"], "1号消防栓")

        res_ch2 = resolve_place({
            "map_ref": ref, "query": "2号充电桩", "semantic": semantic,
            "scene_graph": sg, "walk_graph": walk_graph, "robot_pose": [0.0, 0.0],
        })
        self.assertEqual(res_ch2["state"], "resolved")
        self.assertEqual(res_ch2["name"], "2号充电桩")

        # 2) Zone-scoped batch inspection resolves all facilities in that zone
        res_zone_all = resolve_place({
            "map_ref": ref, "query": "巡检中心广场区所有设施", "semantic": semantic,
            "scene_graph": sg, "walk_graph": walk_graph, "robot_pose": [0.0, 0.0],
        })
        self.assertEqual(res_zone_all["state"], "resolved_set")
        self.assertEqual(len(res_zone_all["entities"]), 2)

        # 3) Planner colloquial, multi-stop, UI button compound, English, status, preview, and negation
        nav = json.loads(Path("capabilities/hardware-autonomy/tools/navigate-survey-place.json").read_text(encoding="utf-8"))
        prev = json.loads(Path("capabilities/hardware-autonomy/tools/preview-survey-place.json").read_text(encoding="utf-8"))
        caps = {**planning.BASE, "navigate_survey_place": nav, "preview_survey_route": prev}

        for q in ("现在速度多少？", "车停稳了吗？", "不要动，告诉我现在在哪", "Where is the robot?"):
            _, steps = planning.plan(q, caps, use_skills=True)
            self.assertEqual([s["tool"] for s in steps], ["status"], q)

        for q in ("1号消防栓离这里多远？", "2号充电桩远不远？", "别走，算一下到1号充电桩有多远", "How far is CH-02?"):
            _, steps = planning.plan(q, caps, use_skills=True)
            self.assertEqual([s["tool"] for s in steps], ["preview_survey_route"], q)

        _, steps_tour = planning.plan("先去1号充电桩，再去2号消防栓", caps, use_skills=True)
        self.assertEqual([s["tool"] for s in steps_tour], ["navigate_survey_place"])
        self.assertEqual(_parse_tour_queries(steps_tour[0]["args"]["place"]), ["1号充电桩", "2号消防栓"])

        for q in ("靠近1号消防栓并查看报告现场状态", "巡检中心广场区并报告区域状态与障碍", "Go to CH-02 and report status"):
            _, steps_c = planning.plan(q, caps, use_skills=True)
            self.assertEqual([s["tool"] for s in steps_c], ["navigate_survey_place", "status"], q)

        _, steps_sn = planning.plan("先汇报当前状态，再去1号消防栓", caps, use_skills=True)
        self.assertEqual([s["tool"] for s in steps_sn], ["status", "navigate_survey_place"])

        with self.assertRaises(planning.Refused) as err:
            planning.plan("请不要去1号消防栓", caps, use_skills=True)
        self.assertEqual(err.exception.code, "planner.negated_motion")


if __name__ == "__main__":
    unittest.main()
