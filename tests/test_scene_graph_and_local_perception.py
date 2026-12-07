"""Comprehensive unit tests for SDD-079:
Hierarchical Global Semantic Scene Graph & Short-TTL Local Obstacle Perception.
"""
from __future__ import annotations

import hashlib
import math
import tempfile
import unittest

from edge_contracts.local_perception import (
    LaserClusterTracker,
    LocalObstacleLayer,
    apply_local_obstacles_to_risk_grid,
    evaluate_local_avoidance,
)
from edge_contracts.scene_graph import (
    build_scene_graph_from_markers,
    is_dynamic_transient,
    is_fungible_category,
    resolve_scene_query,
    topological_distance_m,
)
from exploration.survey_providers import MapStore, build_provider_endpoints
from exploration.survey_semantic import assess_scene_graph, assess_semantics, resolve_place, resolve_place_scene
from perception.semantic_local_bridge import SemanticObservationRouter, VisualDetection


def _digest(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _open_grid(width: int = 80, height: int = 40, resolution: float = 0.5, frame: str = "map") -> dict:
    # 40m x 20m free indoor-outdoor facility floor with outer walls
    cells = [0] * (width * height)
    for x in range(width):
        cells[x] = 100
        cells[(height - 1) * width + x] = 100
    for y in range(height):
        cells[y * width] = 100
        cells[y * width + (width - 1)] = 100
    return {
        "frame": frame,
        "origin": [0.0, 0.0, 0.0],
        "width": width,
        "height": height,
        "resolution": resolution,
        "cells": cells,
    }


def _two_view_obs(
    *,
    label: str,
    category: str | None = None,
    point: list[float],
    obs_idx: int,
    ocr_text: str | None = None,
    building: str | None = None,
    floor: str | None = None,
    zone: str | None = None,
    zone_label: str | None = None,
    environment: str = "indoor",
    attributes: list[str] | None = None,
    aliases: list[str] | None = None,
    frame: str = "map",
) -> list[dict]:
    px, py = float(point[0]), float(point[1])
    base = {
        "frame": frame,
        "source_id": f"cam_{obs_idx}",
        "source_kind": "local_visual_detector",
        "label": label,
        "environment": environment,
    }
    if category:
        base["category"] = category
    if ocr_text:
        base["ocr_text"] = ocr_text
    if building:
        base["building"] = building
    if floor:
        base["floor"] = floor
    if zone:
        base["zone"] = zone
    if zone_label:
        base["zone_label"] = zone_label
    if attributes:
        base["attributes"] = list(attributes)
    if aliases:
        base["aliases"] = list(aliases)
    return [
        {
            **base,
            "stamp_s": 100.0 + obs_idx * 2.0,
            "pose": [px - 1.2, py - 0.3, 0.2],
            "point": [px, py],
            "confidence": 0.91,
            "evidence_ref": _digest(f"v1-{label}-{obs_idx}-{px}-{py}"),
        },
        {
            **base,
            "stamp_s": 100.5 + obs_idx * 2.0,
            "pose": [px - 1.1, py + 0.3, -0.2],
            "point": [px + 0.03, py - 0.02],
            "confidence": 0.93,
            "evidence_ref": _digest(f"v2-{label}-{obs_idx}-{px}-{py}"),
        },
    ]


def _make_scan_with_objects(
    objects_world: list[tuple[float, float, float]],
    robot_pose: tuple[float, float, float] = (0.0, 0.0, 0.0),
    num_rays: int = 360,
    range_max: float = 12.0,
) -> tuple[list[float], float, float]:
    """Synthesize a clean 360-deg LaserScan hitting circular objects in world coordinates."""
    rx, ry, ryaw = robot_pose
    angle_min = -math.pi
    angle_inc = (2.0 * math.pi) / num_rays
    ranges = [range_max] * num_rays
    for i in range(num_rays):
        ang = ryaw + angle_min + i * angle_inc
        dx, dy = math.cos(ang), math.sin(ang)
        best = range_max
        for ox, oy, rad in objects_world:
            # Ray-circle intersection
            fx, fy = rx - ox, ry - oy
            b = 2.0 * (fx * dx + fy * dy)
            c = fx * fx + fy * fy - rad * rad
            disc = b * b - 4.0 * c
            if disc >= 0.0:
                t = (-b - math.sqrt(disc)) * 0.5
                if 0.10 <= t < best:
                    best = t
        ranges[i] = best
    return ranges, angle_min, angle_inc


class SceneGraphAndLocalPerceptionTests(unittest.TestCase):
    def test_ac1_large_facility_multi_instance_and_dynamic_hard_rejection(self) -> None:
        """AC-1: >150 static multi-instance entities promote cleanly while dynamic transients are rejected."""
        grid = _open_grid(width=80, height=40, resolution=0.5, frame="map")
        zones = [
            {
                "zone_id": "zone_a_1f_east",
                "name": "A栋一层东走廊",
                "building": "A栋",
                "floor": "1F",
                "environment": "indoor",
                "polygon_xy": [[1.0, 1.0], [20.0, 1.0], [20.0, 18.0], [1.0, 18.0]],
                "center_xy": [10.0, 9.5],
            },
            {
                "zone_id": "zone_b_2f_west",
                "name": "B栋二层西走廊",
                "building": "B栋",
                "floor": "2F",
                "environment": "indoor",
                "polygon_xy": [[20.0, 1.0], [39.0, 1.0], [39.0, 18.0], [20.0, 18.0]],
                "center_xy": [29.5, 9.5],
            },
        ]

        observations = []
        idx = 0
        # 20 charging docks + 30 meeting rooms + 20 fire hydrants + 85 shelves = 155 static instances (>128!)
        for k in range(20):
            x = 3.0 + (k % 10) * 3.4
            y = 3.0 + (k // 10) * 2.5
            observations.extend(
                _two_view_obs(
                    label="充电桩",
                    category="charging_dock",
                    point=[x, y],
                    obs_idx=idx,
                    ocr_text=f"D{k+1:02d}",
                )
            )
            idx += 1
        for k in range(30):
            x = 3.2 + (k % 10) * 3.4
            y = 8.0 + (k // 10) * 2.2
            observations.extend(
                _two_view_obs(
                    label="会议室",
                    category="meeting_room",
                    point=[x, y],
                    obs_idx=idx,
                    ocr_text=f"A{201 + k}",
                    attributes=["靠窗"] if k % 5 == 0 else [],
                )
            )
            idx += 1
        for k in range(20):
            x = 3.5 + (k % 10) * 3.4
            y = 14.5 + (k // 10) * 1.5
            observations.extend(
                _two_view_obs(
                    label="消防栓",
                    category="fire_hydrant",
                    point=[x, y],
                    obs_idx=idx,
                    ocr_text=f"FH{k+1:02d}",
                )
            )
            idx += 1
        for k in range(85):
            x = 2.5 + (k % 17) * 2.0
            y = 16.5 + (k // 17) * 0.6
            if y >= 18.8:
                y = 18.2
            observations.extend(
                _two_view_obs(
                    label=f"货架{k+1}",
                    category="shelf",
                    point=[x, y],
                    obs_idx=idx,
                    ocr_text=f"S{k+1:03d}",
                )
            )
            idx += 1

        # Mix in dynamic transient observations (pedestrian + cart + temporary box) that MUST be rejected!
        for dyn_label in ("行人", "手推车", "person", "temporary_box"):
            observations.extend(_two_view_obs(label=dyn_label, point=[10.0, 10.0], obs_idx=idx))
            idx += 1

        res = assess_scene_graph({
            "map_id": "mega-campus-01",
            "frame": "map",
            "grid": grid,
            "pose": [5.0, 5.0],
            "zones": zones,
            "observations": observations,
        })
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["rejected_dynamic"]), 8)  # 4 dynamic targets x 2 views
        sg = res["scene_graph"]
        self.assertEqual(sg["stats"]["entity_count"], 155)
        self.assertEqual(sg["stats"]["confirmed_count"], 155)
        self.assertEqual(sg["stats"]["rejected_dynamic_count"], 0)
        # Ensure ZERO dynamic categories leaked into global scene graph
        self.assertFalse(any(is_dynamic_transient(e["category"]) for e in sg["entities"]))
        # Verify automatic zone polygon assignment worked
        docks = [e for e in sg["entities"] if e["category"] == "charging_dock"]
        self.assertEqual(len(docks), 20)
        self.assertTrue(all(d["fungible"] for d in docks))
        self.assertTrue(any(d["floor"] == "1F" and d["building"] == "A栋" for d in docks))
        self.assertTrue(any(d["floor"] == "2F" and d["building"] == "B栋" for d in docks))

    def test_ac2_four_stage_nl_resolution_topo_distance_fallback_and_disambiguation(self) -> None:
        """AC-2: Fungible nearest via walk_graph, busy fallback, specific disambiguation, batch set."""
        map_ref = {"id": "campus-big", "frame": "map", "revision": _digest("rev-1"), "digest": _digest("rev-1")}
        # Topology: robot is at (0, 0).
        # Dock B is geometrically closer (2.0 m straight through a wall!) but topologically 40.0 m away!
        # Dock A is geometrically 5.0 m away, topologically ONLY 5.0 m along the corridor!
        walk_graph = {
            "nodes": {
                "n_robot": {"x": 0.0, "y": 0.0},
                "n_dock_a": {"x": 5.0, "y": 0.0},
                "n_far": {"x": 22.0, "y": 0.0},
                "n_dock_b": {"x": 2.0, "y": 2.0},
            },
            "edges": [
                ["n_robot", "n_dock_a", 5.0],
                ["n_dock_a", "n_far", 17.0],
                ["n_far", "n_dock_b", 23.0],
            ],
        }
        markers = [
            {
                "entity_id": "poi-dock-a",
                "name": "A栋东侧1号充电桩",
                "category": "charging_dock",
                "ocr_text": "D01",
                "building": "A栋",
                "floor": "1F",
                "zone": "z_east",
                "zone_label": "A栋一层东走廊",
                "environment": "indoor",
                "anchor": [5.0, 0.0],
                "entrance_pose": [4.5, 0.0, 0.0],
                "state": "confirmed",
            },
            {
                "entity_id": "poi-dock-b",
                "name": "A栋隔墙2号充电桩",
                "category": "charging_dock",
                "ocr_text": "D02",
                "building": "A栋",
                "floor": "1F",
                "zone": "z_west",
                "zone_label": "A栋一层西走廊",
                "environment": "indoor",
                "anchor": [2.0, 2.0],
                "entrance_pose": [2.0, 2.0, 0.0],
                "state": "confirmed",
            },
            {
                "entity_id": "poi-mr-302",
                "name": "A302会议室",
                "category": "meeting_room",
                "ocr_text": "A302",
                "building": "A栋",
                "floor": "3F",
                "zone": "z_3f_e",
                "zone_label": "A栋三层东走廊",
                "attributes": ["靠窗", "玻璃门"],
                "environment": "indoor",
                "anchor": [10.0, 2.0],
                "entrance_pose": [9.5, 2.0, 0.0],
                "state": "confirmed",
            },
            {
                "entity_id": "poi-mr-305",
                "name": "A305会议室",
                "category": "meeting_room",
                "ocr_text": "A305",
                "building": "A栋",
                "floor": "3F",
                "zone": "z_3f_w",
                "zone_label": "A栋三层西走廊",
                "attributes": ["角落"],
                "environment": "indoor",
                "anchor": [18.0, 2.0],
                "entrance_pose": [17.5, 2.0, 0.0],
                "state": "confirmed",
            },
            {
                "entity_id": "poi-fh-201",
                "name": "二楼东消防栓",
                "category": "fire_hydrant",
                "ocr_text": "FH01",
                "building": "A栋",
                "floor": "2F",
                "environment": "indoor",
                "anchor": [4.0, 0.0],
                "entrance_pose": [4.0, 0.0, 0.0],
                "state": "confirmed",
            },
            {
                "entity_id": "poi-fh-202",
                "name": "二楼西消防栓",
                "category": "fire_hydrant",
                "ocr_text": "FH02",
                "building": "A栋",
                "floor": "2F",
                "environment": "indoor",
                "anchor": [12.0, 0.0],
                "entrance_pose": [12.0, 0.0, 0.0],
                "state": "confirmed",
            },
        ]
        sg = build_scene_graph_from_markers(map_ref, markers, walk_graph=walk_graph)

        # 1) Topological distance strictly beats straight-line Euclidean distance!
        d_a, conn_a = topological_distance_m([0.0, 0.0], [4.5, 0.0], walk_graph)
        d_b, conn_b = topological_distance_m([0.0, 0.0], [2.0, 2.0], walk_graph)
        self.assertTrue(conn_a and conn_b)
        self.assertLess(d_a, 6.0)
        self.assertGreater(d_b, 40.0)

        # 2) Fungible query ("去充电桩") -> deterministically picks topologically nearest Dock A (0-LLM!)
        r_dock = resolve_scene_query(sg, "帮我去充电桩", robot_pose=[0.0, 0.0])
        self.assertEqual(r_dock["state"], "resolved")
        self.assertFalse(r_dock["llm_used"])
        self.assertEqual(r_dock["entity_id"], "poi-dock-a")
        self.assertEqual(r_dock["selection_reason"], "nearest_fungible_available")
        self.assertEqual(len(r_dock["fallback_candidates"]), 1)
        self.assertEqual(r_dock["fallback_candidates"][0]["entity_id"], "poi-dock-b")

        # 3) If Dock A is occupied at runtime -> 0-LLM instant fallback to Dock B!
        r_fallback = resolve_scene_query(
            sg, "去充电桩", robot_pose=[0.0, 0.0], unavailable_entity_ids=["poi-dock-a"]
        )
        self.assertEqual(r_fallback["state"], "resolved")
        self.assertEqual(r_fallback["entity_id"], "poi-dock-b")
        self.assertEqual(r_fallback["skipped_unavailable_ids"], ["poi-dock-a"])

        # 4) Specific entity ("去会议室") -> NEVER guesses; returns bounded disambiguation candidates!
        r_amb = resolve_scene_query(sg, "去会议室", robot_pose=[0.0, 0.0])
        self.assertEqual(r_amb["state"], "ambiguous")
        self.assertEqual(len(r_amb["candidates"]), 2)

        # 5) Adding OCR code ("去A302会议室") or attribute ("去三楼靠窗的会议室") -> unique resolved!
        r_ocr = resolve_scene_query(sg, "去A302会议室", robot_pose=[0.0, 0.0])
        self.assertEqual(r_ocr["state"], "resolved")
        self.assertEqual(r_ocr["entity_id"], "poi-mr-302")
        r_attr = resolve_scene_query(sg, "去三楼靠窗的会议室", robot_pose=[0.0, 0.0])
        self.assertEqual(r_attr["state"], "resolved")
        self.assertEqual(r_attr["entity_id"], "poi-mr-302")

        # 6) Batch coverage query ("巡检二楼所有消防栓") -> resolved_set with all 2F hydrants
        r_set = resolve_scene_query(sg, "巡检二楼所有消防栓", robot_pose=[0.0, 0.0])
        self.assertEqual(r_set["state"], "resolved_set")
        self.assertEqual(r_set["count"], 2)
        self.assertEqual({e["entity_id"] for e in r_set["entities"]}, {"poi-fh-201", "poi-fh-202"})
        self.assertTrue(is_fungible_category("charging_dock"))
        self.assertFalse(is_fungible_category("meeting_room"))

    def test_ac3_local_obstacle_tracking_glass_hazard_ttl_and_monotonic_safety(self) -> None:
        """AC-3: LiDAR dynamic vs static tracking, visual glass_door risk, TTL purge, monotonic iron law."""
        tracker = LaserClusterTracker(max_range_m=6.0, dynamic_speed_mps=0.20, track_ttl_s=2.0)
        layer = LocalObstacleLayer(default_ttl_s=2.0)

        # Frame 1..4: Pedestrian walking straight toward robot at -0.8 m/s (from x=3.2 to 2.0m),
        # while a static box sits still at (2.8, 1.5).
        tracks = []
        for k in range(4):
            t_s = 10.0 + k * 0.5
            ped_x = 3.2 - 0.4 * k  # v_x = -0.8 m/s approaching robot at (0, 0)
            ranges, amin, ainc = _make_scan_with_objects([(ped_x, 0.0, 0.22), (2.8, 1.5, 0.20)])
            tracks = tracker.update_from_scan(
                ranges=ranges,
                angle_min=amin,
                angle_increment=ainc,
                range_min=0.10,
                range_max=12.0,
                robot_pose=(0.0, 0.0, 0.0),
                stamp_s=t_s,
            )
            for tr in tracks:
                layer.upsert(tr)

        active = layer.active(11.5)
        dyn = [o for o in active if o.dynamic]
        stat = [o for o in active if not o.dynamic]
        self.assertEqual(len(dyn), 1)
        self.assertEqual(len(stat), 1)
        self.assertGreater(dyn[0].speed_mps(), 0.55)
        self.assertLess(dyn[0].vx_mps, -0.50)

        # Approaching pedestrian at x=2.0m, v=-0.8m/s -> TTC ~1.85s -> YIELD_WAIT
        advice = evaluate_local_avoidance(active, robot_pose=(0.0, 0.0, 0.0), robot_vx_mps=0.0)
        self.assertEqual(advice["action"], "YIELD_WAIT")
        self.assertIsNotNone(advice["min_ttc_s"])
        self.assertLess(advice["min_ttc_s"], 3.0)
        self.assertFalse(advice["persist_to_global_map"])

        # Add low-rate visual glass_door hazard (invisible to LiDAR!) -> monotonically raises local risk
        glass = layer.upsert_visual_hazard(
            track_id="vis-glass-1",
            category="glass_door",
            x_m=1.5,
            y_m=0.0,
            radius_m=0.20,
            stamp_s=11.5,
            confidence=0.92,
        )
        self.assertEqual(glass.risk, 0.98)

        # Build a small 20x20 grid (0.2m) with cell (1, 1) geometrically occupied (=100)
        w, h, res = 20, 20, 0.2
        cells = [0] * (w * h)
        cells[1 * w + 1] = 100  # hard geometric obstacle
        base_risk = [0.1] * (w * h)
        base_risk[1 * w + 1] = 0.0  # even if prior risk mistakenly says 0.0!
        overlaid = apply_local_obstacles_to_risk_grid(
            cells,
            base_risk,
            width=w,
            height=h,
            resolution=res,
            origin_x=0.0,
            origin_y=-2.0,
            obstacles=[glass],
        )
        # Monotonic safety iron law: geometric wall cell MUST be 1.0, glass cell MUST rise to 0.98, never lower!
        self.assertEqual(overlaid[1 * w + 1], 1.0)
        glass_idx = int((0.0 - (-2.0)) / res) * w + int(1.5 / res)
        self.assertGreaterEqual(overlaid[glass_idx], 0.98)
        self.assertTrue(all(overlaid[i] >= base_risk[i] for i in range(w * h)))

        # Short-TTL expiry: after 3.5 s with no updates, ALL local obstacles expire cleanly (zero ghosts!)
        expired_active = layer.active(15.5)
        self.assertEqual(expired_active, [])
        clear_advice = evaluate_local_avoidance(expired_active, robot_pose=(0.0, 0.0, 0.0))
        self.assertEqual(clear_advice["action"], "CLEAR")

    def test_ac4_router_split_mapstore_scene_graph_and_legacy_compat(self) -> None:
        """AC-4: Dual-stream router isolation, MapStore scene_graph persistence, & legacy API compat."""
        router = SemanticObservationRouter(frame="map")
        dets = [
            VisualDetection(label="行人", anchor_xy=(1.8, 0.1), confidence=0.94, stamp_s=200.0, vx_mps=-0.5),
            VisualDetection(label="玻璃门", anchor_xy=(2.2, 0.0), confidence=0.90, stamp_s=200.0),
            VisualDetection(
                label="充电桩",
                category="charging_dock",
                ocr_text="D07",
                anchor_xy=(4.0, 1.0),
                confidence=0.95,
                stamp_s=200.0,
                floor="1F",
                building="A栋",
            ),
        ]
        out = router.process_visual_detections(dets, robot_pose=(0.0, 0.0, 0.0), stamp_s=200.0)
        # Pedestrian + glass_door go EXCLUSIVELY to local avoidance; charging_dock goes to global map!
        self.assertEqual(len(out["routed_local"]), 2)
        self.assertEqual({o["category"] for o in out["routed_local"]}, {"person", "glass_door"})
        self.assertEqual(len(out["global_observations"]), 1)
        self.assertEqual(out["global_observations"][0]["category"], "charging_dock")
        self.assertEqual(out["global_observations"][0]["ocr_text"], "D07")

        # Test MapStore companion scene_graph.json publish/load + /scene-query provider endpoint
        grid = _open_grid(width=40, height=40, resolution=0.5, frame="map")
        obs = _two_view_obs(
            label="充电桩",
            category="charging_dock",
            point=[6.0, 6.0],
            obs_idx=1,
            ocr_text="D07",
            floor="1F",
            building="A栋",
        )
        assessed = assess_scene_graph({
            "map_id": "site-alpha",
            "frame": "map",
            "grid": grid,
            "pose": [4.0, 6.0],
            "observations": obs,
        })
        with tempfile.TemporaryDirectory() as td:
            store = MapStore(td)
            pub = store.publish({
                "map_id": "site-alpha",
                "operation_id": "op-sdd079-1",
                "robot_id": "lingao-01",
                "calibration_id": "cal.rev.670b16481eb53c82",
                "stamp_ns": 1796369000000000000,
                "state": "completed",
                "reason": "survey_complete",
                "grid": grid,
                "semantic": assessed["candidates"],
                "scene_graph": assessed["scene_graph"],
            })
            ref = pub["map_ref"]
            loaded = store.load({"map_id": "site-alpha", "revision": ref["revision"]})
            self.assertIn("scene_graph", loaded)
            self.assertEqual(loaded["scene_graph"]["stats"]["confirmed_count"], 1)

            # Dynamic transient MUST be refused if someone tries to publish it directly into MapStore!
            bad_marker = dict(assessed["candidates"][0], entity_id="poi-bad-ped", name="行人", category="person")
            with self.assertRaises(ValueError):
                store.publish({
                    "map_id": "site-bad",
                    "operation_id": "op-sdd079-bad",
                    "robot_id": "lingao-01",
                    "calibration_id": "cal.rev.670b16481eb53c82",
                    "stamp_ns": 1796369000000000001,
                    "state": "completed",
                    "reason": "bad",
                    "grid": grid,
                    "semantic": [bad_marker],
                })

            # Verify /scene-query provider endpoint is wired & legacy /resolve still works 100%!
            endpoints = build_provider_endpoints(td, role="semantic")
            self.assertIn("/scene-query", endpoints)
            q_res = endpoints["/scene-query"]({
                "query": "去充电桩",
                "map_ref": ref,
                "scene_graph": loaded["scene_graph"],
                "robot_pose": [4.0, 6.0],
            })
            self.assertEqual(q_res["state"], "resolved")
            self.assertEqual(q_res["ocr_text"], "D07")

            legacy_res = resolve_place({"query": "充电桩", "map_ref": ref, "semantic": loaded["semantic"]})
            self.assertEqual(legacy_res["state"], "resolved")

            # Legacy assess_semantics (multi_instance=False) keeps exact legacy behavior (ambiguous_location)
            dup_obs = obs + _two_view_obs(label="充电桩", point=[12.0, 12.0], obs_idx=2)
            legacy_ass = assess_semantics({
                "map_id": "legacy-map",
                "frame": "map",
                "grid": grid,
                "pose": [4.0, 6.0],
                "observations": dup_obs,
            })
            self.assertTrue(all(c["reason"] == "ambiguous_location" for c in legacy_ass["candidates"]))


if __name__ == "__main__":
    unittest.main()
