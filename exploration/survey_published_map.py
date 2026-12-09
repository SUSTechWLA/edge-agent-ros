"""Read-only published-map query, semantic costmap projection, diagnosis & 6-layer atlas builder (SDD-095).

Extracted from ``exploration.survey_session`` so published-map queries, semantic projections,
mission scene graphs, and boundary diagnosis stay pure functions with zero ``rclpy`` imports,
while ``Survey`` remains the sole owner of task lifecycle state and durable checkpoints.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import time

from edge_contracts.occupancy import Grid, finite, grid_cells_view
from edge_contracts.semantic_costmap import (
    LOCOMOTION_PROFILES,
    conditional_preference_cost,
    monotonic_cell_admitted,
    validate_semantic_layers,
)
from edge_contracts.semantic_scene import attach_sign_entities, compact_scene
from exploration.survey_helpers import SURFACE_STEPPABLE, _normalize_yaw, _polyline_length, xy

TERMINAL_STATES = frozenset({"SUCCEEDED", "BLOCKED", "RECOVERY_REQUIRED"})


def synthesize_semantic_base(row, grid, config):
    cell_count = len(grid.cells)
    ttl_ns = max(1_000_000_000, int(float(config.get("semantic_ttl_s", 15.0)) * 1_000_000_000))
    stamp_ns = max(1, int(float(row.get("updated") or time.time()) * 1_000_000_000))
    loc_default = row.get("locomotion_profile") or config.get("locomotion_profile", "lingao_wheeled")
    if loc_default not in LOCOMOTION_PROFILES:
        loc_default = "lingao_wheeled"
    explicit = row.get("semantic_layers")
    if isinstance(explicit, dict):
        validated = validate_semantic_layers(explicit, cell_count, now_ns=explicit.get("stamp_ns", stamp_ns))
        return {
            "source_ref": validated["source_ref"],
            "stamp_ns": validated["stamp_ns"],
            "valid_until_ns": validated["valid_until_ns"],
            "risk": [round(v, 3) for v in validated["risk"]],
            "traversable": [round(v, 3) for v in validated["traversable"]],
            "preferred": [round(v, 3) for v in validated["preferred"]],
            "steppable": [round(v, 3) for v in validated["steppable"]],
            "locomotion_profile": validated["locomotion_profile"],
            "risk_block": validated["risk_block"],
            "min_traversable": validated["min_traversable"],
            "min_steppable": validated["min_steppable"],
            "risk_weight": validated["risk_weight"],
            "pref_weight": validated["pref_weight"],
            "steppable_weight": validated["steppable_weight"],
            "origin_mode": "explicit_prior",
            "vocabulary_labels": sorted(k for k in (explicit.get("vocabulary") or {}) if k != "other"),
        }
    seed = json.dumps(
        [row.get("id"), row.get("map_ref"), cell_count, row.get("markers", []),
         row.get("avoid", []), (row.get("anomaly") or {}).get("xy"), loc_default],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    source_ref = hashlib.sha256(seed).hexdigest()
    scene = row.get("scene_geometry")
    same_scene = isinstance(scene, dict) and scene.get("frame") == grid.frame
    zones = []
    barriers = []
    if same_scene:
        for z in (scene.get("zones") or []):
            b = z.get("bounds") if isinstance(z, dict) else None
            if isinstance(b, list) and len(b) == 4 and all(finite(v) for v in b):
                zones.append((b[0], b[1], b[2], b[3], z.get("kind", "indoor")))
        for f in (scene.get("features") or []):
            pos = f.get("xy") if isinstance(f, dict) else None
            sz = f.get("size") if isinstance(f, dict) else None
            if (isinstance(pos, list) and len(pos) >= 2 and all(finite(v) for v in pos[:2])
                    and isinstance(sz, list) and len(sz) >= 2 and all(finite(v) for v in sz[:2])
                    and f.get("kind") in ("barrier", "wall")):
                pad = 0.24 if f.get("kind") == "barrier" else 0.12
                barriers.append((pos[0] - sz[0] * 0.5 - pad, pos[1] - sz[1] * 0.5 - pad,
                                 pos[0] + sz[0] * 0.5 + pad, pos[1] + sz[1] * 0.5 + pad, f.get("kind")))
    avoids = []
    for item in (row.get("avoid") or []):
        c = item.get("center") if isinstance(item, dict) else None
        rad = item.get("radius") if isinstance(item, dict) else None
        if isinstance(c, list) and len(c) >= 2 and all(finite(v) for v in c[:2]) and finite(rad) and rad > 0:
            avoids.append((c[0], c[1], float(rad)))
    anomaly = row.get("anomaly") if isinstance(row.get("anomaly"), dict) else None
    anomaly_xy = anomaly.get("xy") if anomaly and isinstance(anomaly.get("xy"), list) and len(anomaly["xy"]) >= 2 else None
    approaches = []
    for mark in (row.get("markers") or []):
        if not isinstance(mark, dict) or mark.get("status") != "confirmed":
            continue
        ent = mark.get("entrance")
        if isinstance(ent, list) and len(ent) >= 2 and all(finite(v) for v in ent[:2]):
            approaches.append((ent[0], ent[1]))
        elif finite(mark.get("x")) and finite(mark.get("y")):
            approaches.append((mark["x"], mark["y"]))
    risk, trav, pref, step = [0.0] * cell_count, [1.0] * cell_count, [0.5] * cell_count, [1.0] * cell_count
    width, res = grid.width, grid.resolution
    ox, oy, c_yaw, s_yaw = grid.ox, grid.oy, grid.c, grid.s
    vocab = set()
    for idx, val in enumerate(grid.cells):
        lx = ((idx % width) + 0.5) * res
        ly = ((idx // width) + 0.5) * res
        wx = ox + c_yaw * lx - s_yaw * ly
        wy = oy + s_yaw * lx + c_yaw * ly
        if val > 49:
            risk[idx], trav[idx], pref[idx], step[idx] = 1.0, 0.0, 0.0, 0.0
            continue
        if val < 0:
            r, t, p, st = 0.34, 0.65, 0.35, 0.85
        else:
            r, t, p, st = 0.08 + 0.005 * val, 0.96 - 0.004 * val, 0.56, 1.0
            vocab.add("clear_floor")
        for x0, y0, x1, y1, zkind in zones:
            if x0 <= wx <= x1 and y0 <= wy <= y1:
                if zkind == "indoor" and val >= 0:
                    p = max(p, 0.84)
                    r = min(r, 0.06)
                    vocab.add("indoor_corridor")
                elif zkind == "transition":
                    p = max(p, 0.72)
                    r = max(r, 0.22)
                    vocab.add("doorway_transition")
                elif zkind == "outdoor" and val >= 0:
                    p = max(p, 0.68)
                    r = max(r, 0.12)
                    vocab.add("paved_walkway")
        for bx0, by0, bx1, by1, fkind in barriers:
            if bx0 <= wx <= bx1 and by0 <= wy <= by1:
                if fkind == "barrier":
                    r = max(r, 0.64)
                    t = min(t, 0.52)
                    p = min(p, 0.22)
                    st = min(st, 0.72)
                    vocab.add("caution_barrier")
                else:
                    r = max(r, 0.28)
                    p = min(p, 0.38)
        for ax, ay in approaches:
            if math.hypot(wx - ax, wy - ay) <= 0.45 and val >= 0:
                p = max(p, 0.92)
                r = min(r, 0.05)
                vocab.add("verified_entrance")
        for cx, cy, rad in avoids:
            dist = math.hypot(wx - cx, wy - cy)
            if dist <= rad:
                r = max(r, 0.86)
                t = min(t, 0.22)
                p = min(p, 0.08)
                st = min(st, 0.30)
                vocab.add("deferred_hazard")
            elif dist <= rad * 1.8:
                r = max(r, 0.54)
                p = min(p, 0.25)
        if anomaly_xy and all(finite(v) for v in anomaly_xy[:2]):
            if math.hypot(wx - anomaly_xy[0], wy - anomaly_xy[1]) <= 0.35:
                r = max(r, 0.68)
                p = min(p, 0.20)
                vocab.add("pending_review_zone")
        risk[idx] = round(min(1.0, max(0.0, r)), 3)
        trav[idx] = round(min(1.0, max(0.0, t)), 3)
        pref[idx] = round(min(1.0, max(0.0, p)), 3)
        step[idx] = round(min(1.0, max(0.0, st)), 3)
    raw_layers = {
        "stamp_ns": stamp_ns,
        "valid_until_ns": stamp_ns + ttl_ns,
        "source_ref": source_ref,
        "risk": risk,
        "traversable": trav,
        "preferred": pref,
        "steppable": step,
        "locomotion_profile": loc_default,
        "min_steppable": 0.0,
        "steppable_weight": 0.0,
    }
    validated = validate_semantic_layers(raw_layers, cell_count, now_ns=stamp_ns)
    return {
        "source_ref": validated["source_ref"],
        "stamp_ns": validated["stamp_ns"],
        "valid_until_ns": validated["valid_until_ns"],
        "risk": risk,
        "traversable": trav,
        "preferred": pref,
        "steppable": step,
        "locomotion_profile": validated["locomotion_profile"],
        "risk_block": validated["risk_block"],
        "min_traversable": validated["min_traversable"],
        "min_steppable": validated["min_steppable"],
        "risk_weight": validated["risk_weight"],
        "pref_weight": validated["pref_weight"],
        "steppable_weight": validated["steppable_weight"],
        "origin_mode": "map_semantic_synthesis",
        "vocabulary_labels": sorted(vocab) or ["clear_floor"],
    }


def build_mission_scene(row, grid, source_ref, stamp_ns):
    nodes, edges = [], []
    pose = row.get("pose") if isinstance(row.get("pose"), dict) else None
    scene = row.get("scene_geometry") if isinstance(row.get("scene_geometry"), dict) else None
    same_scene = bool(scene and scene.get("frame") == grid.frame)
    regions = []
    current_region_id = None
    if same_scene:
        for idx, z in enumerate((scene.get("zones") or [])[:3]):
            b = z.get("bounds") if isinstance(z, dict) else None
            if not (isinstance(b, list) and len(b) == 4 and all(finite(v) for v in b)):
                continue
            rid = f"zone.{z.get('id') or idx}"[:48]
            label = str(z.get("label") or z.get("kind") or rid)[:64]
            node = {"id": rid, "label": label, "kind": "region", "state": "confirmed",
                    "position_m": [round((b[0] + b[2]) * 0.5, 3), round((b[1] + b[3]) * 0.5, 3)]}
            nodes.append(node)
            regions.append(node)
            if (pose and pose.get("frame") == grid.frame and finite(pose.get("x")) and finite(pose.get("y"))
                    and b[0] <= pose["x"] <= b[2] and b[1] <= pose["y"] <= b[3] and current_region_id is None):
                current_region_id = rid
    if not regions:
        area = row.get("area")
        center = ([(area[0] + area[2]) * 0.5, (area[1] + area[3]) * 0.5]
                  if isinstance(area, list) and len(area) == 4 and all(finite(v) for v in area)
                  else grid.center(len(grid.cells) // 2))
        node = {"id": "zone.survey", "label": "任务作业区", "kind": "region", "state": "observed",
                "position_m": [round(center[0], 3), round(center[1], 3)]}
        nodes.append(node)
        regions.append(node)
        current_region_id = "zone.survey"
    if pose and pose.get("frame") == grid.frame and finite(pose.get("x")) and finite(pose.get("y")):
        robot_node = {"id": "robot", "label": "当前机体", "kind": "viewpoint", "state": "observed",
                      "position_m": [round(pose["x"], 3), round(pose["y"], 3)]}
        yaw = _normalize_yaw(pose.get("yaw"))
        if yaw is not None:
            robot_node["yaw_rad"] = yaw
        nodes.append(robot_node)
        if current_region_id:
            edges.append(["robot", "inside", current_region_id])
    place_nodes = []
    dest_entity = (row.get("destination") or {}).get("entity_id") if isinstance(row.get("destination"), dict) else None
    for idx, mark in enumerate((row.get("markers") or [])[:4]):
        mark_id = mark.get("id") or mark.get("entity_id")
        if not isinstance(mark, dict) or not finite(mark.get("x")) or not finite(mark.get("y")) or len(nodes) >= 10:
            continue
        pid = f"place.{mark_id or idx}"[:48]
        state = "confirmed" if mark.get("status") == "confirmed" else "proposed"
        pnode = {"id": pid, "label": str(mark.get("label") or mark_id or pid)[:64],
                 "kind": "place", "state": state,
                 "position_m": [round(mark["x"], 3), round(mark["y"], 3)]}
        nodes.append(pnode)
        place_nodes.append((mark_id, pnode))
        _, attached_edges = attach_sign_entities(pnode, regions, max_distance_m=18.0, relation="attached_to", max_links=1)
        edges.extend(attached_edges)
        if dest_entity and mark_id == dest_entity and any(n["id"] == "robot" for n in nodes):
            edges.append(["robot", "approach_to", pid])
    hazards = []
    anomaly = row.get("anomaly") if isinstance(row.get("anomaly"), dict) else None
    if anomaly and isinstance(anomaly.get("xy"), list) and len(anomaly["xy"]) >= 2 and all(finite(v) for v in anomaly["xy"][:2]):
        hazards.append(("hazard.anomaly", str(anomaly.get("label") or "待复核区域")[:64], anomaly["xy"][:2]))
    for idx, item in enumerate((row.get("avoid") or [])[:2]):
        c = item.get("center") if isinstance(item, dict) else None
        if isinstance(c, list) and len(c) >= 2 and all(finite(v) for v in c[:2]):
            hazards.append((f"hazard.avoid_{idx + 1}", f"避让高危区 #{idx + 1}", c[:2]))
    anchor_targets = [*regions, *(p for _, p in place_nodes)]
    for hid, hlabel, hpos in hazards:
        if len(nodes) >= 12:
            break
        hnode = {"id": hid, "label": hlabel, "kind": "object", "state": "observed",
                 "position_m": [round(hpos[0], 3), round(hpos[1], 3)]}
        nodes.append(hnode)
        _, guard_edges = attach_sign_entities(hnode, anchor_targets, max_distance_m=8.0, relation="guards", max_links=2)
        edges.extend(guard_edges)
    valid_ids = {n["id"] for n in nodes[:12]}
    bounded_edges = [e for e in edges if e[0] in valid_ids and e[2] in valid_ids][:16]
    try:
        return compact_scene({
            "version": 1,
            "scope": "sensor_snapshot",
            "frame": grid.frame,
            "source_ref": source_ref,
            "stamp_ns": str(max(1, int(stamp_ns))),
            "map_ref": None,
            "nodes": nodes[:12],
            "edges": bounded_edges,
            "omitted": max(0, len(row.get("markers") or []) - 4),
        })
    except ValueError:
        return None


def project_semantic_costmap(selected, config: dict, semantic_cache: dict):
    raw_grid = selected.get("grid")
    if not isinstance(raw_grid, dict) or "origin" not in raw_grid:
        return None, None
    try:
        grid = Grid(raw_grid)
    except (KeyError, TypeError, ValueError):
        return None, None
    cell_count = len(grid.cells)
    if not 1 <= cell_count <= 131072:
        return None, None
    sig = (
        selected.get("id"),
        id(raw_grid),
        selected.get("updated"),
        len(selected.get("markers") or []),
        len(selected.get("avoid") or []),
        (selected.get("anomaly") or {}).get("id") if isinstance(selected.get("anomaly"), dict) else None,
        id(selected.get("semantic_layers")),
    )
    cached = semantic_cache.get(selected.get("id"))
    if cached and cached["sig"] == sig:
        base = cached["base"]
    else:
        try:
            base = synthesize_semantic_base(selected, grid, config)
        except ValueError:
            return None, None
        if len(semantic_cache) >= 16:
            semantic_cache.pop(next(iter(semantic_cache)), None)
        semantic_cache[selected.get("id")] = {"sig": sig, "base": base}
    archived = selected.get("status") in TERMINAL_STATES or selected.get("kind") == "map_import"
    now_ns = base["stamp_ns"] if archived else max(base["stamp_ns"], int(time.time() * 1_000_000_000))
    route_sem = selected.get("last_route_semantic") or {}
    stale = bool(
        route_sem.get("stale") is True
        or (not archived and (now_ns > base["valid_until_ns"] or now_ns < base["stamp_ns"]))
    )
    ttl_remaining_s = (0.0 if stale else round(max(0.0, (base["valid_until_ns"] - now_ns) / 1_000_000_000), 1))
    admitted_cells = geom_blocked = sem_vetoed = preferred_cells = known_free = 0
    risk_arr, trav_arr, pref_arr = base["risk"], base["traversable"], base["preferred"]
    step_arr = base["steppable"]
    r_block, min_trav, min_step = base["risk_block"], base["min_traversable"], base["min_steppable"]
    for idx, val in enumerate(grid.cells):
        if val > 49:
            geom_blocked += 1
            continue
        if val < 0:
            continue
        known_free += 1
        ok = monotonic_cell_admitted(
            True, risk=risk_arr[idx], traversable=trav_arr[idx], steppable=step_arr[idx],
            stale=stale, risk_block=r_block, min_traversable=min_trav, min_steppable=min_step,
        )
        if ok:
            admitted_cells += 1
            if pref_arr[idx] >= 0.65:
                preferred_cells += 1
        else:
            sem_vetoed += 1
    pose = selected.get("pose") if isinstance(selected.get("pose"), dict) else None
    robot_idx = (grid.index([pose["x"], pose["y"]])
                 if pose and pose.get("frame") == grid.frame and finite(pose.get("x")) and finite(pose.get("y"))
                 else -1)
    robot_pref = pref_arr[robot_idx] if 0 <= robot_idx < cell_count else 0.0
    robot_risk = risk_arr[robot_idx] if 0 <= robot_idx < cell_count else 0.0
    robot_step = step_arr[robot_idx] if 0 <= robot_idx < cell_count else 1.0
    robot_mult = round(conditional_preference_cost(
        risk=robot_risk, preferred=robot_pref,
        robot_preferred=robot_pref if not stale else 0.0,
        steppable=robot_step,
        risk_weight=base["risk_weight"], pref_weight=base["pref_weight"],
        steppable_weight=base["steppable_weight"],
    ), 2) if not stale else 1.0
    loc_id = base["locomotion_profile"]
    loc_prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
    costmap = {
        "frame": grid.frame,
        "width": grid.width,
        "height": grid.height,
        "resolution": grid.resolution,
        "origin": [grid.ox, grid.oy, grid.yaw],
        "source_ref": base["source_ref"],
        "stamp_ns": str(base["stamp_ns"]),
        "valid_until_ns": str(base["valid_until_ns"]),
        "stale": stale,
        "archived": archived,
        "ttl_remaining_s": ttl_remaining_s,
        "origin_mode": base["origin_mode"],
        "vocabulary": base["vocabulary_labels"],
        "locomotion_profile": loc_id,
        "locomotion_label": loc_prof["label"],
        "risk_block": r_block,
        "min_traversable": min_trav,
        "min_steppable": min_step,
        "risk_weight": base["risk_weight"],
        "pref_weight": base["pref_weight"],
        "steppable_weight": base["steppable_weight"],
        "risk": risk_arr,
        "traversable": trav_arr,
        "preferred": pref_arr,
        "steppable": step_arr,
        "summary": {
            "known_free_cells": known_free,
            "admitted_cells": admitted_cells,
            "geometric_blocked_cells": geom_blocked,
            "semantic_vetoed_cells": sem_vetoed,
            "preferred_cells": preferred_cells,
            "robot_on_preferred": bool(not stale and robot_pref >= 0.5),
            "robot_preferred": round(robot_pref, 3),
            "robot_steppable": round(robot_step, 3),
            "robot_cost_multiplier": robot_mult,
        },
    }
    scene = build_mission_scene(selected, grid, base["source_ref"], base["stamp_ns"])
    return costmap, scene


def build_long_horizon_summary(selected, config: dict):
    if selected.get("kind") == "map_import":
        loc_id = (selected.get("evidence") or {}).get("locomotion_profile") or config.get("locomotion_profile", "lingao_wheeled")
        prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
        return {
            "locomotion_profile": loc_id,
            "locomotion_label": prof["label"],
            "kinematics": prof["kinematics"],
            "ground_clearance_m": prof["ground_clearance_m"],
            "min_steppable": prof["min_steppable"],
            "distance_traveled_m": 0.0,
            "planned_total_m": 0.0,
            "remaining_m": 0.0,
            "progress_pct": 0.0,
            "elapsed_s": 0.0,
            "completed_legs": 0,
            "remaining_legs": 0,
            "current_surface": "paved",
            "planner_source": "map_import",
            "tour_stops": [],
        }
    loc_id = selected.get("locomotion_profile") or config.get("locomotion_profile", "lingao_wheeled")
    prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
    traveled = round(float(selected.get("distance_traveled_m", 0.0)), 2)
    planned = round(float(selected.get("planned_total_m", 0.0)), 2)
    end_ts = selected.get("finished_at") or (selected.get("updated") if selected.get("status") in TERMINAL_STATES else time.time())
    created = selected.get("created") or end_ts
    elapsed_s = round(max(0.0, float(end_ts) - float(created)), 1)
    rem_legs = len(selected.get("relay_queue") or []) + (1 if selected.get("status") not in TERMINAL_STATES and selected.get("goal") else 0)
    if selected.get("status") == "SUCCEEDED":
        remaining_m = 0.0
        progress_pct = 100.0
    else:
        gpath = (selected.get("global_path") or {}).get("points")
        if isinstance(gpath, list) and len(gpath) >= 2:
            pose = selected.get("pose")
            rem_pts = [xy(pose), *gpath[1:]] if isinstance(pose, dict) and finite(pose.get("x")) and finite(pose.get("y")) else gpath
            remaining_m = round(_polyline_length(rem_pts), 2)
        else:
            remaining_m = round(max(0.0, planned - traveled), 2)
        denom = max(planned, traveled + remaining_m, 0.01)
        progress_pct = round(min(99.5, max(0.0, 100.0 * traveled / denom)), 1) if planned > 0 or traveled > 0 else 0.0
    return {
        "locomotion_profile": loc_id,
        "locomotion_label": prof["label"],
        "kinematics": prof["kinematics"],
        "ground_clearance_m": prof["ground_clearance_m"],
        "min_steppable": prof["min_steppable"],
        "distance_traveled_m": traveled,
        "planned_total_m": planned,
        "remaining_m": remaining_m,
        "progress_pct": progress_pct,
        "elapsed_s": elapsed_s,
        "completed_legs": int(selected.get("steps", 0)),
        "remaining_legs": rem_legs,
        "current_surface": selected.get("current_surface", "paved"),
        "planner_source": selected.get("planner_source", "local"),
        "tour_stops": deepcopy(selected.get("tour_stops") or []),
        **({"topology_plan": deepcopy(selected["topology_plan"])} if isinstance(selected.get("topology_plan"), dict) else {}),
        **({"localization": deepcopy(selected["localization"])} if isinstance(selected.get("localization"), dict) else {}),
    }


def build_boundary_diagnosis(selected, config: dict):
    if not selected or selected.get("kind") == "map_import":
        return None
    status = selected.get("status")
    phase = selected.get("phase")
    override = selected.get("diagnosis_override")
    is_dynamic_hold = phase in ("RECHECKING_CLEARANCE", "DYNAMIC_HOLD", "DYNAMIC_RECHECK")
    if status not in ("BLOCKED", "RECOVERY_REQUIRED", "WAITING_OPERATOR") and not is_dynamic_hold and not override:
        return None
    pose = selected.get("pose") if isinstance(selected.get("pose"), dict) else None
    pose_str = f"({pose['x']:.2f}, {pose['y']:.2f}) m" if pose and finite(pose.get("x")) and finite(pose.get("y")) else "未知"
    speed_str = f"{pose['speed']:.2f} m/s" if pose and finite(pose.get("speed")) else "未知"
    loc_id = selected.get("locomotion_profile") or config.get("locomotion_profile", "lingao_wheeled")
    prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
    stops = selected.get("tour_stops") or []
    arrived_count = sum(1 for s in stops if s.get("status") == "arrived")
    sys_state = {
        "pose": pose_str,
        "speed": speed_str,
        "locomotion": prof["label"],
        "distance_traveled_m": round(float(selected.get("distance_traveled_m", 0.0)), 2),
        "stops_progress": f"{arrived_count} / {len(stops)}" if stops else "—",
        "map_revision": (selected.get("map_ref") or {}).get("revision", "")[:12] or "—",
    }
    if isinstance(override, dict):
        return {**deepcopy(override), "system_state": sys_state}
    dest = selected.get("destination") if isinstance(selected.get("destination"), dict) else {}
    reason = selected.get("reason") or "任务触碰系统安全或能力边界"
    if is_dynamic_hold:
        return {
            "severity": "warning",
            "boundary_kind": "dynamic_obstacle_hold",
            "title": "动态行人/障碍净空复查保护中",
            "summary": "局部激光跟踪到通道净距不足（要求 ≥ 0.55 m），机体已按原操作安全刹停并等待连续净空证据。",
            "system_state": sys_state,
            "suggestions": [
                "保持观察：通道清空并累计 5 帧（≥ 650 ms）连续净空后将自动沿原地图续跑",
                "若障碍长期封堵超过复查预算，系统将自动保留停稳状态并转入受阻上报",
            ],
            "candidate_commands": [],
        }
    if status == "WAITING_OPERATOR":
        return {
            "severity": "warning",
            "boundary_kind": "operator_review_required",
            "title": "自主补扫已达上限 · 请求值班员决策",
            "summary": reason,
            "system_state": sys_state,
            "suggestions": [
                "在右侧「需要现场判断」卡片点击「标记待复核并继续」跳过局部盲区，或点击「允许再补扫」重试",
            ],
            "candidate_commands": [],
        }
    if status == "RECOVERY_REQUIRED":
        return {
            "severity": "error",
            "boundary_kind": "stop_verification_required",
            "title": "物理控制权停稳回执待核验 · 禁止盲目重发",
            "summary": reason,
            "system_state": sys_state,
            "suggestions": [
                "检查 edge_core / edge_gateway 与激光里程计链路，确认车体物理静止后再下发后续任务",
                "DSH 物理轨安全门禁已锁定新动作，防止结果未知时重复叠加运动副作用",
            ],
            "candidate_commands": [],
        }
    d_state = dest.get("state")
    if d_state == "ambiguous":
        cands = [c.get("name") for c in (dest.get("candidates") or []) if isinstance(c, dict) and c.get("name")]
        return {
            "severity": "warning",
            "boundary_kind": "ambiguous_place",
            "title": "任务边界上报：目标地点名称存在歧义（零误动作拦截）",
            "summary": reason,
            "system_state": sys_state,
            "suggestions": [
                "未向底盘下发任何速度指令；请补充室内/室外区域限定词或点击下方候选指令直接重发",
            ],
            "candidate_commands": [f"前往{name}" for name in cands[:6]],
        }
    if d_state == "unknown":
        known_names = [m.get("label") or m.get("name") for m in (selected.get("markers") or []) if m.get("status") == "confirmed"]
        return {
            "severity": "warning",
            "boundary_kind": "unknown_place",
            "title": "任务边界上报：请求地点超出当前已登记语义地图",
            "summary": reason,
            "system_state": sys_state,
            "suggestions": [
                "未向底盘下发任何速度指令；请从当前地图已核验地标中选择目的地，或先对新区域执行自主探索建图",
            ],
            "candidate_commands": [f"前往{name}" for name in known_names[:5] if name],
        }
    if "新鲜位姿" in reason or "观测" in reason:
        bkind, title = "sensor_freshness_boundary", "任务边界上报：传感器同步或新鲜度门禁触发"
    elif "预算" in reason or "超时" in reason:
        bkind, title = "budget_exhausted", "任务边界上报：运行时间预算或单段时限耗尽"
    else:
        bkind, title = "corridor_blocked", "任务边界上报：可通行走廊受阻并已安全停车"
    return {
        "severity": "warning",
        "boundary_kind": bkind,
        "title": title,
        "summary": reason,
        "system_state": sys_state,
        "suggestions": [
            "核对当前地图局部三维激光点云与障碍分布，确认走廊净距满足车身包络后再重新规划",
            "若需绕行其他地标，可在任务输入框指定分段途经点重新下发",
        ],
        "candidate_commands": [],
    }


def find_source_map_row(rows, selected):
    if not selected:
        return None
    if selected.get("kind") in ("survey", "map_import"):
        return selected
    ref = selected.get("map_ref")
    if isinstance(ref, dict) and ref.get("id"):
        for row in reversed(list(rows.values())):
            if row.get("kind") in ("survey", "map_import") and row.get("map_ref") == ref:
                return row
    return None


def build_map_atlas(rows, selected, config: dict):
    if not selected:
        return None
    source_row = find_source_map_row(rows, selected) or selected
    evidence = selected.get("evidence") if isinstance(selected.get("evidence"), dict) else {}
    src_evidence = source_row.get("evidence") if isinstance(source_row.get("evidence"), dict) else {}
    cal_id = (
        evidence.get("calibration_id")
        or src_evidence.get("calibration_id")
        or (selected.get("publish_input") or {}).get("calibration_id")
        or config.get("calibration_id")
        or "uncalibrated"
    )
    raw_grid = selected.get("grid")
    known_free = occupied_cnt = unknown_cnt = 0
    if isinstance(raw_grid, dict):
        try:
            for c in grid_cells_view(raw_grid):
                if c < 0:
                    unknown_cnt += 1
                elif c > 49:
                    occupied_cnt += 1
                else:
                    known_free += 1
        except ValueError:
            pass

    obs_by_label = {}
    for obs in (source_row.get("observations") or selected.get("observations") or []):
        if isinstance(obs, dict) and obs.get("label") and isinstance(obs.get("pose"), list) and len(obs["pose"]) >= 2:
            pts = obs_by_label.setdefault(obs["label"], [])
            px, py = round(float(obs["pose"][0]), 3), round(float(obs["pose"][1]), 3)
            if not pts or math.dist(pts[-1][:2], (px, py)) >= 0.16:
                pts.append([px, py, round(float(obs["pose"][2]), 3) if len(obs["pose"]) >= 3 else 0.0])
    cand_by_id = {}
    for c in (source_row.get("candidates") or selected.get("candidates") or []):
        if isinstance(c, dict) and c.get("entity_id"):
            cand_by_id[c["entity_id"]] = c

    landmarks_detail = []
    raw_markers = selected.get("markers") or source_row.get("markers") or []
    for m in raw_markers[:48]:
        if not isinstance(m, dict):
            continue
        mid = m.get("id") or m.get("entity_id") or ""
        label = m.get("label") or m.get("name") or mid
        cand = cand_by_id.get(mid, {})
        anchor = cand.get("anchor") or [m.get("x", 0.0), m.get("y", 0.0)]
        entrance = m.get("entrance") or cand.get("entrance_pose")
        views = obs_by_label.get(label, [])[-10:]
        if not views and isinstance(cand.get("observations"), list):
            for co in cand["observations"][-10:]:
                if isinstance(co, dict) and isinstance(co.get("pose"), list) and len(co["pose"]) >= 2:
                    vp = [round(float(co["pose"][0]), 3), round(float(co["pose"][1]), 3),
                          round(float(co["pose"][2]), 3) if len(co["pose"]) >= 3 else 0.0]
                    if not views or math.dist(views[-1][:2], vp[:2]) >= 0.16:
                        views.append(vp)
        baseline_m = 0.0
        if len(views) >= 2:
            baseline_m = round(max(math.dist(a[:2], b[:2]) for i, a in enumerate(views) for b in views[i + 1:]), 3)
        landmarks_detail.append({
            "id": mid,
            "name": label,
            "status": m.get("status") or cand.get("state") or "proposed",
            "anchor": [round(float(anchor[0]), 3), round(float(anchor[1]), 3)],
            "entrance_pose": [round(float(v), 4) for v in entrance[:3]] if isinstance(entrance, list) and len(entrance) >= 3 else None,
            "environment": m.get("environment") or cand.get("environment") or "indoor",
            "zone_label": m.get("zone_label") or cand.get("zone_label") or "",
            "aliases": list((m.get("aliases") or cand.get("aliases") or [])[:6]),
            "viewpoints": views[:8],
            "view_count": len(views),
            "baseline_m": baseline_m,
        })

    avoid_src = selected.get("avoid") or source_row.get("avoid") or []
    avoid_regions = [
        {"center": [round(float(a["center"][0]), 3), round(float(a["center"][1]), 3)],
         "radius": round(float(a["radius"]), 3)}
        for a in avoid_src[:48]
        if isinstance(a, dict) and isinstance(a.get("center"), list) and len(a["center"]) == 2 and finite(a.get("radius"))
    ]
    rad_m = float(config.get("radius", 0.30))
    margin_m = float(config.get("clearance_margin_m", 0.25) or 0.0)

    wg = (
        selected.get("walk_graph")
        or src_evidence.get("walk_graph")
        or evidence.get("walk_graph")
    )
    raw_structs = (
        (wg.get("structures") if isinstance(wg, dict) else None)
        or src_evidence.get("structures")
        or evidence.get("structures")
        or []
    )
    topo_nodes = []
    topo_edges = []
    topo_structures = []
    topo_derived = False
    if isinstance(wg, dict) and isinstance(wg.get("nodes"), dict):
        node_items = list(wg["nodes"].items())[:96]
        node_xy_map = {}
        marker_by_xy = {}
        for lm in landmarks_detail:
            pt = lm["entrance_pose"][:2] if lm.get("entrance_pose") else lm["anchor"]
            marker_by_xy[lm["name"]] = pt
        for nid, coords in node_items:
            if isinstance(coords, list) and len(coords) >= 2:
                pt = [round(float(coords[0]), 3), round(float(coords[1]), 3)]
                node_xy_map[nid] = pt
                matched_name = next((name for name, mpt in marker_by_xy.items() if math.dist(pt, mpt) <= 1.8), None)
                topo_nodes.append({
                    "id": str(nid),
                    "label": matched_name or str(nid),
                    "xy": pt,
                    "is_landmark": bool(matched_name),
                })
        seen_edges = set()
        raw_edges = wg.get("edges") or []
        for edge in raw_edges:
            if isinstance(edge, dict):
                u, v = str(edge.get("u") or edge.get("from") or ""), str(edge.get("v") or edge.get("to") or "")
                surf = str(edge.get("surface") or "paved")
            elif isinstance(edge, list) and len(edge) >= 2:
                u, v = str(edge[0]), str(edge[1])
                surf = str(edge[2]) if len(edge) >= 3 and isinstance(edge[2], str) else "paved"
            else:
                continue
            if u in node_xy_map and v in node_xy_map and u != v:
                pair_k = tuple(sorted((u, v)))
                if pair_k in seen_edges or len(topo_edges) >= 192:
                    continue
                seen_edges.add(pair_k)
                pa, pb = node_xy_map[u], node_xy_map[v]
                step_val = round(float(SURFACE_STEPPABLE.get(surf, 1.0)), 2)
                topo_edges.append({
                    "from": u,
                    "to": v,
                    "a": pa,
                    "b": pb,
                    "surface": surf,
                    "steppable": step_val,
                    "length_m": round(math.dist(pa, pb), 2),
                })
        for st in raw_structs[:32]:
            if not isinstance(st, dict) or not st.get("id"):
                continue
            b = st.get("bounds")
            center = st.get("center")
            if not (isinstance(center, list) and len(center) == 2) and isinstance(b, list) and len(b) == 4:
                center = [round((b[0] + b[2]) * 0.5, 2), round((b[1] + b[3]) * 0.5, 2)]
            topo_structures.append({
                "id": str(st["id"]),
                "name": str(st.get("name") or st.get("label") or st["id"]),
                "aliases": list((st.get("aliases") or [])[:4]),
                "center": center,
                "bounds": [round(float(x), 2) for x in b[:4]] if isinstance(b, list) and len(b) >= 4 else None,
                "loopable": bool(st.get("loopable", True)),
            })
    elif landmarks_detail:
        topo_derived = True
        confirmed_lms = [lm for lm in landmarks_detail if lm["status"] == "confirmed"] or landmarks_detail
        for idx, lm in enumerate(confirmed_lms[:24]):
            pt = lm["entrance_pose"][:2] if lm.get("entrance_pose") else lm["anchor"]
            topo_nodes.append({
                "id": lm["id"] or f"node.{idx + 1}",
                "label": lm["name"],
                "xy": [round(float(pt[0]), 3), round(float(pt[1]), 3)],
                "is_landmark": True,
            })
        for i in range(len(topo_nodes) - 1):
            na, nb = topo_nodes[i], topo_nodes[i + 1]
            topo_edges.append({
                "from": na["id"],
                "to": nb["id"],
                "a": na["xy"],
                "b": nb["xy"],
                "surface": "indoor",
                "steppable": 1.0,
                "length_m": round(math.dist(na["xy"], nb["xy"]), 2),
            })

    return {
        "schema_version": 1,
        "calibration_id": str(cal_id),
        "robot_id": str(config.get("robot_id", "lingao.wheeled")),
        "occupancy_stats": {
            "free_cells": known_free,
            "occupied_cells": occupied_cnt,
            "unknown_cells": unknown_cnt,
            "resolution_m": round(float(raw_grid["resolution"]), 3) if isinstance(raw_grid, dict) and finite(raw_grid.get("resolution")) else 0.10,
        },
        "landmarks": landmarks_detail,
        "safety_envelope": {
            "calibration_id": str(cal_id),
            "footprint_radius_m": round(rad_m, 3),
            "clearance_margin_m": round(margin_m, 3),
            "preferred_corridor_m": round(rad_m + margin_m, 3),
            "avoid_regions": avoid_regions,
        },
        "roam_profiles": {
            k: {
                "id": v["id"],
                "label": v["label"],
                "ground_clearance_m": v["ground_clearance_m"],
                "min_steppable": v["min_steppable"],
                "steppable_weight": v["steppable_weight"],
            }
            for k, v in LOCOMOTION_PROFILES.items()
        },
        "orthophoto": {
            "has_campus_atlas": bool(src_evidence.get("source") == "campus_large.layout" or evidence.get("source") == "campus_large.layout"),
            "has_local_3d": bool(selected.get("local_observation")),
        },
        "topology": {
            "derived": topo_derived,
            "node_count": len(topo_nodes),
            "edge_count": len(topo_edges),
            "structure_count": len(topo_structures),
            "nodes": topo_nodes,
            "edges": topo_edges,
            "structures": topo_structures,
        },
    }
