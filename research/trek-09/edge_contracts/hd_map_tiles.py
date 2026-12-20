"""FAST-LIVO2 + GNSS manual HD map trajectory rectifier, sparse corridor tile archive, and subgrid compiler.

Pure Python standard library (Layer 0 `edge_contracts/`). Bridges Stage 1 verified indoor calibration
(`active_calibration.json` + GNSS lever-arm) and Stage 2 manual indoor/outdoor FAST-LIVO2 collection
into geo-anchored `map (WGS84 ENU)` multi-resolution HD maps with O(1) per-leg ROAM subgrid extraction.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import time
from typing import Any, Iterable, Optional, Sequence
import zlib

from edge_contracts.calibration_registry import validate_active_calibration_record
from edge_contracts.gnss_enu import (
    RtkGgaObservation,
    SE2Transform,
    lla_to_enu,
    parse_rtk_gngga_json,
    wrap_angle,
)
from edge_contracts.occupancy import Grid
from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES, validate_semantic_layers


TERRAIN_SMOOTH_PAVED = 0
TERRAIN_GRAVEL = 1
TERRAIN_CURB_STEP = 2
TERRAIN_INDOOR = 3

TERRAIN_SPECS: dict[int, tuple[str, dict[str, float]]] = {
    TERRAIN_SMOOTH_PAVED: ("paved_walkway", {"risk": 0.06, "traversable": 0.98, "preferred": 0.88, "steppable": 1.00}),
    TERRAIN_GRAVEL: ("gravel_trail", {"risk": 0.20, "traversable": 0.88, "preferred": 0.62, "steppable": 0.76}),
    TERRAIN_CURB_STEP: ("curb_step", {"risk": 0.46, "traversable": 0.72, "preferred": 0.25, "steppable": 0.45}),
    TERRAIN_INDOOR: ("indoor_corridor", {"risk": 0.05, "traversable": 0.98, "preferred": 0.92, "steppable": 1.00}),
}


def _finite(v: Any) -> bool:
    return type(v) in (int, float) and math.isfinite(float(v))


def _interp_pose_at_stamp(poses: Sequence[dict[str, Any]], stamp_s: float, max_dt_s: float = 0.45) -> Optional[dict[str, float]]:
    if not poses:
        return None
    lo, hi = 0, len(poses) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if float(poses[mid]["stamp_s"]) < stamp_s:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        dt = abs(float(poses[0]["stamp_s"]) - stamp_s)
        return poses[0] if dt <= max_dt_s else None
    p0, p1 = poses[lo - 1], poses[lo]
    t0, t1 = float(p0["stamp_s"]), float(p1["stamp_s"])
    if min(abs(stamp_s - t0), abs(stamp_s - t1)) > max_dt_s and not (t0 <= stamp_s <= t1):
        return None
    denom = max(1e-9, t1 - t0)
    alpha = min(1.0, max(0.0, (stamp_s - t0) / denom))
    x = float(p0["x"]) + alpha * (float(p1["x"]) - float(p0["x"]))
    y = float(p0["y"]) + alpha * (float(p1["y"]) - float(p0["y"]))
    yaw = wrap_angle(float(p0["yaw"]) + alpha * wrap_angle(float(p1["yaw"]) - float(p0["yaw"])))
    arc_s = float(p0.get("arc_s", 0.0)) + alpha * (float(p1.get("arc_s", 0.0)) - float(p0.get("arc_s", 0.0)))
    return {"stamp_s": stamp_s, "x": x, "y": y, "yaw": yaw, "arc_s": arc_s}


def rectify_manual_trajectory_with_gnss(
    poses_odom: Sequence[dict[str, Any]],
    gnss_samples: Sequence[dict[str, Any]],
    *,
    origin_lla: Optional[Sequence[float]] = None,
    lever_arm_xy: tuple[float, float] = (-0.08, 0.0),
    smooth_bandwidth_m: float = 4.5,
) -> dict[str, Any]:
    """Align a manual FAST-LIVO2 trajectory (`camera_init`/`odom`) onto WGS84 ENU via GPS pose-graph smoothing.

    Indoor segments without GPS (`s < s_first_gps` or `s > s_last_gps`) inherit the boundary rigid SE(2)
    transform without non-rigid distortion, preserving crisp indoor walls/doorways while eliminating
    cumulative outdoor open-field FAST-LIVO2 drift.
    """
    if len(poses_odom) < 2:
        raise ValueError("manual_trajectory_requires_at_least_2_poses")
    ordered_poses: list[dict[str, float]] = []
    for raw in sorted(poses_odom, key=lambda item: float(item["stamp_s"])):
        x, y, yaw, ts = float(raw["x"]), float(raw["y"]), wrap_angle(float(raw["yaw"])), float(raw["stamp_s"])
        if not all(math.isfinite(v) for v in (x, y, yaw, ts)):
            continue
        arc = 0.0
        if ordered_poses:
            arc = ordered_poses[-1]["arc_s"] + math.hypot(x - ordered_poses[-1]["x"], y - ordered_poses[-1]["y"])
        ordered_poses.append({"stamp_s": ts, "x": x, "y": y, "yaw": yaw, "z": float(raw.get("z", 0.0)), "arc_s": arc})
    if len(ordered_poses) < 2:
        raise ValueError("no_valid_trajectory_poses")

    parsed_gnss: list[tuple[float, RtkGgaObservation]] = []
    for g in gnss_samples:
        ts = float(g["stamp_s"])
        obs_obj = g.get("observation")
        if isinstance(obs_obj, RtkGgaObservation):
            obs = obs_obj
        elif isinstance(g.get("gngga_json"), str):
            try:
                obs = parse_rtk_gngga_json(g["gngga_json"])
            except ValueError:
                continue
        elif all(_finite(g.get(k)) for k in ("latitude", "longitude")):
            q = int(g.get("fix_quality", 4))
            obs = RtkGgaObservation(
                fix_quality=q,
                quality_label="RTK_FIXED" if q == 4 else ("RTK_FLOAT" if q == 5 else "DGPS"),
                latitude=float(g["latitude"]),
                longitude=float(g["longitude"]),
                altitude=float(g.get("altitude", 0.0)),
                satellites=int(g.get("satellites", 18)),
                hdop=float(g.get("hdop", 0.8)),
                diff_age=0.5,
                admitted_tight=(q == 4),
                admitted_coarse=(q in (2, 4, 5)),
                pos_std_m=0.03 if q == 4 else (0.22 if q == 5 else 0.65),
            )
        else:
            continue
        if obs.admitted_coarse and obs.fix_quality in (2, 4, 5):
            parsed_gnss.append((ts, obs))

    if len(parsed_gnss) < 2:
        raise ValueError("insufficient_valid_gnss_anchors_for_outdoor_hd_map")

    if origin_lla is None:
        best_ref = next((obs for _, obs in parsed_gnss if obs.fix_quality == 4), parsed_gnss[0][1])
        resolved_origin = [round(best_ref.latitude, 7), round(best_ref.longitude, 7), round(best_ref.altitude, 3)]
    else:
        resolved_origin = [float(v) for v in origin_lla[:3]]

    lx, ly = float(lever_arm_xy[0]), float(lever_arm_xy[1])
    # Anchor tuples: (arc_s, ant_ox, ant_oy, odom_yaw, east, north, weight)
    anchors: list[tuple[float, float, float, float, float, float, float]] = []
    for ts, obs in parsed_gnss:
        interp = _interp_pose_at_stamp(ordered_poses, ts)
        if interp is None:
            continue
        east, north, _ = lla_to_enu(obs.latitude, obs.longitude, obs.altitude, resolved_origin)
        cy, sy = math.cos(interp["yaw"]), math.sin(interp["yaw"])
        ant_ox = interp["x"] + cy * lx - sy * ly
        ant_oy = interp["y"] + sy * lx + cy * ly
        sig = max(0.025, float(obs.pos_std_m))
        anchors.append((interp["arc_s"], ant_ox, ant_oy, interp["yaw"], east, north, 1.0 / (sig * sig)))

    if len(anchors) < 2:
        raise ValueError("no_time_synchronized_gnss_odom_pairs")
    span = max(
        math.hypot(anchors[i][1] - anchors[j][1], anchors[i][2] - anchors[j][2])
        for i in range(len(anchors))
        for j in range(i + 1, len(anchors))
    )
    if span < 0.80:
        raise ValueError("manual_mapping_gnss_baseline_too_short")

    # 1. Robust global SE(2) alignment T_global: odom -> map(ENU)
    weights = [a[6] for a in anchors]
    global_tf = SE2Transform()
    for _ in range(4):
        w_sum = sum(weights)
        mx_o = sum(w * a[1] for w, a in zip(weights, anchors)) / w_sum
        my_o = sum(w * a[2] for w, a in zip(weights, anchors)) / w_sum
        mx_e = sum(w * a[4] for w, a in zip(weights, anchors)) / w_sum
        my_n = sum(w * a[5] for w, a in zip(weights, anchors)) / w_sum
        s_cos = sum(w * ((a[1] - mx_o) * (a[4] - mx_e) + (a[2] - my_o) * (a[5] - my_n)) for w, a in zip(weights, anchors))
        s_sin = sum(w * ((a[1] - mx_o) * (a[5] - my_n) - (a[2] - my_o) * (a[4] - mx_e)) for w, a in zip(weights, anchors))
        gyaw = math.atan2(s_sin, s_cos)
        gc, gs = math.cos(gyaw), math.sin(gyaw)
        global_tf = SE2Transform(mx_e - (gc * mx_o - gs * my_o), my_n - (gs * mx_o + gc * my_o), gyaw)
        new_w = []
        for a in anchors:
            pe, pn = global_tf.apply_point([a[1], a[2]])
            err = math.hypot(pe - a[4], pn - a[5])
            # Allow smooth drift up to 6% of trajectory length during global seed, reject gross GPS spikes
            gate = max(0.8, 0.08 * ordered_poses[-1]["arc_s"])
            new_w.append(a[6] * (1.0 if err <= gate else (gate / max(1e-6, err)) ** 2))
        weights = new_w

    # 2. Compute anchor-level residuals (dx, dy, dyaw) for smooth non-rigid outdoor drift rectification
    # Estimate local chord yaw error between anchors separated by >= 2.0 m
    anchor_residuals: list[tuple[float, float, float, float, float]] = []
    for i, a in enumerate(anchors):
        pe, pn = global_tf.apply_point([a[1], a[2]])
        rx = a[4] - pe
        ry = a[5] - pn
        if math.hypot(rx, ry) > max(3.5, 0.12 * max(10.0, ordered_poses[-1]["arc_s"])):
            # Skip extreme GPS multipath spike
            continue
        dyaw_est = 0.0
        dyaw_w = 0.0
        for j in range(max(0, i - 6), min(len(anchors), i + 7)):
            if i == j:
                continue
            b = anchors[j]
            chord_o = math.hypot(b[1] - a[1], b[2] - a[2])
            if 1.8 <= chord_o <= 28.0:
                ang_o = wrap_angle(math.atan2(b[2] - a[2], b[1] - a[1]) + global_tf.yaw)
                ang_m = math.atan2(b[5] - a[5], b[4] - a[4])
                w_pair = min(a[6], b[6]) * chord_o
                dyaw_est += w_pair * wrap_angle(ang_m - ang_o)
                dyaw_w += w_pair
        local_dyaw = (dyaw_est / dyaw_w) if dyaw_w > 0.0 else 0.0
        anchor_residuals.append((a[0], rx, ry, local_dyaw, weights[i]))

    if not anchor_residuals:
        raise ValueError("all_gnss_anchors_rejected_as_outliers")

    s_min_gps = anchor_residuals[0][0]
    s_max_gps = anchor_residuals[-1][0]
    inv_2bw2 = 1.0 / max(1.0, 2.0 * smooth_bandwidth_m * smooth_bandwidth_m)

    def _warp_residual_at_s(s_query: float) -> tuple[float, float, float]:
        # Local linear kernel estimator in arc-length `s`: eliminates boundary bias at the
        # indoor/outdoor doorway (`s_min_gps`) and tracks open-field scale drift with zero lag.
        sc = min(s_max_gps, max(s_min_gps, s_query))
        s0 = s1 = s2 = 0.0
        tx0 = tx1 = ty0 = ty1 = wc = ws = 0.0
        for sa, rx, ry, dyaw, wa in anchor_residuals:
            ds = sa - sc
            ker = wa * math.exp(-(ds * ds) * inv_2bw2)
            if ker <= 1e-15:
                continue
            s0 += ker
            s1 += ker * ds
            s2 += ker * ds * ds
            tx0 += ker * rx
            tx1 += ker * ds * rx
            ty0 += ker * ry
            ty1 += ker * ds * ry
            wc += ker * math.cos(dyaw)
            ws += ker * math.sin(dyaw)
        if s0 <= 1e-12:
            return 0.0, 0.0, 0.0
        det = s0 * s2 - s1 * s1
        if det > 1e-6 * (s0 * s0):
            wx = (s2 * tx0 - s1 * tx1) / det
            wy = (s2 * ty0 - s1 * ty1) / det
        else:
            wx = tx0 / s0
            wy = ty0 / s0
        return wx, wy, math.atan2(ws, wc)

    rectified_poses: list[dict[str, Any]] = []
    for p in ordered_poses:
        gx, gy = global_tf.apply_point([p["x"], p["y"]])
        gyaw = wrap_angle(p["yaw"] + global_tf.yaw)
        wx, wy, wdyaw = _warp_residual_at_s(p["arc_s"])
        # Compensate rotation around keyframe center so indoor rigid subtrees rotate cleanly around doorway
        mx = gx + wx
        my = gy + wy
        myaw = wrap_angle(gyaw + wdyaw)
        # Local rigid transform T_map_from_odom_i at this keyframe: p_map = R(tf_yaw)*p_odom + [tf_tx, tf_ty]
        tf_yaw = wrap_angle(myaw - p["yaw"])
        ct, st = math.cos(tf_yaw), math.sin(tf_yaw)
        tf_tx = mx - (ct * p["x"] - st * p["y"])
        tf_ty = my - (st * p["x"] + ct * p["y"])
        in_gnss_zone = (s_min_gps - 1.5) <= p["arc_s"] <= (s_max_gps + 1.5)
        rectified_poses.append({
            "stamp_s": p["stamp_s"],
            "arc_s": round(p["arc_s"], 3),
            "odom_xy_yaw": [round(p["x"], 4), round(p["y"], 4), round(p["yaw"], 5)],
            "map_x": round(mx, 4),
            "map_y": round(my, 4),
            "map_z": round(p["z"], 4),
            "map_yaw": round(myaw, 5),
            "local_t_map_odom": [round(tf_tx, 5), round(tf_ty, 5), round(tf_yaw, 6)],
            "gnss_covered": in_gnss_zone,
        })

    # Post-rectification RMS against GNSS anchors
    sq_errs = []
    for sa, _, _, _, _ in anchor_residuals:
        pass
    for ts, obs in parsed_gnss:
        if obs.fix_quality != 4:
            continue
        # Find nearest rectified pose
        best_p = min(rectified_poses, key=lambda rp: abs(rp["stamp_s"] - ts))
        if abs(best_p["stamp_s"] - ts) > 0.35:
            continue
        east, north, _ = lla_to_enu(obs.latitude, obs.longitude, obs.altitude, resolved_origin)
        cy, sy = math.cos(best_p["map_yaw"]), math.sin(best_p["map_yaw"])
        pred_e = best_p["map_x"] + cy * lx - sy * ly
        pred_n = best_p["map_y"] + sy * lx + cy * ly
        sq_errs.append((pred_e - east) ** 2 + (pred_n - north) ** 2)
    post_rms = round(math.sqrt(sum(sq_errs) / len(sq_errs)), 4) if sq_errs else 0.0

    return {
        "origin_lla": resolved_origin,
        "global_t_map_odom": global_tf.to_list(),
        "total_distance_m": round(ordered_poses[-1]["arc_s"], 2),
        "gnss_anchor_count": len(anchor_residuals),
        "post_rectification_rms_m": post_rms,
        "rectified_poses": rectified_poses,
    }


def _encode_tile_arrays(cells: list[int], terrain: list[int]) -> str:
    # Pack each cell as 2 bytes: signed int8 cell (-1, 0, 100) + uint8 terrain code, then zlib + base64
    buf = bytearray(len(cells) * 2)
    for i, (c, t) in enumerate(zip(cells, terrain)):
        buf[2 * i] = (int(c) + 256) & 0xFF
        buf[2 * i + 1] = int(t) & 0xFF
    return base64.b64encode(zlib.compress(bytes(buf), level=6)).decode("ascii")


def _decode_tile_arrays(encoded: str, expected_len: int) -> tuple[list[int], list[int]]:
    raw = zlib.decompress(base64.b64decode(encoded.encode("ascii")))
    if len(raw) != expected_len * 2:
        raise ValueError("corrupted_hd_tile_payload")
    cells: list[int] = []
    terrain: list[int] = []
    for i in range(expected_len):
        b0 = raw[2 * i]
        cells.append(b0 - 256 if b0 >= 128 else b0)
        terrain.append(raw[2 * i + 1])
    return cells, terrain


def _build_auto_walk_graph(
    rectified_poses: Sequence[dict[str, Any]],
    waypoints: Sequence[dict[str, Any]],
    *,
    node_spacing_m: float = 9.0,
    loop_closure_dist_m: float = 2.6,
    corridor_width_m: float = 3.2,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    nodes: dict[str, list[float]] = {}
    node_labels: dict[str, str] = {}
    edges: list[dict[str, Any]] = []

    traj_node_ids: list[tuple[str, float, str]] = []
    last_s = -1e9
    for idx, rp in enumerate(rectified_poses):
        is_end = idx in (0, len(rectified_poses) - 1)
        if is_end or (rp["arc_s"] - last_s) >= node_spacing_m:
            nid = f"hd_wp_{len(traj_node_ids) + 1:03d}"
            nodes[nid] = [round(rp["map_x"], 3), round(rp["map_y"], 3)]
            surf = "paved" if rp.get("gnss_covered", True) else "indoor"
            node_labels[nid] = f"采集航点 #{len(traj_node_ids) + 1}"
            traj_node_ids.append((nid, rp["arc_s"], surf))
            last_s = rp["arc_s"]

    for (u, _, surf_u), (v, _, surf_v) in zip(traj_node_ids, traj_node_ids[1:]):
        dist = round(math.dist(nodes[u], nodes[v]), 3)
        if dist >= 0.05:
            surf = "indoor" if (surf_u == "indoor" and surf_v == "indoor") else "paved"
            edges.append({
                "from": u,
                "to": v,
                "surface": surf,
                "steppable": 1.0,
                "width_m": corridor_width_m,
                "length_m": dist,
            })

    # Automatic intersection / loop-closure edges where manual walk crossed itself!
    existing_pairs = {(e["from"], e["to"]) for e in edges} | {(e["to"], e["from"]) for e in edges}
    for i, (u, su, surf_u) in enumerate(traj_node_ids):
        for j in range(i + 2, len(traj_node_ids)):
            v, sv, _ = traj_node_ids[j]
            if abs(sv - su) < node_spacing_m * 1.8 or (u, v) in existing_pairs:
                continue
            d = math.dist(nodes[u], nodes[v])
            if d <= loop_closure_dist_m:
                existing_pairs.add((u, v))
                edges.append({
                    "from": u,
                    "to": v,
                    "surface": surf_u,
                    "steppable": 1.0,
                    "width_m": corridor_width_m,
                    "length_m": round(d, 3),
                })

    semantic_markers: list[dict[str, Any]] = []
    for idx, wp in enumerate(waypoints):
        entity_id = str(wp.get("entity_id") or wp.get("id") or f"poi.hd.{idx + 1}")
        name = str(wp["name"])
        aliases = [str(a) for a in (wp.get("aliases") or []) if str(a).strip() and str(a) != name]
        env = str(wp.get("environment") or "outdoor")
        zone = str(wp.get("zone") or ("indoor_zone" if env == "indoor" else "outdoor_field"))
        zone_label = str(wp.get("zone_label") or ("内场作业区" if env == "indoor" else "外场高精地图区"))

        if isinstance(wp.get("map_xy"), (list, tuple)) and len(wp["map_xy"]) >= 2:
            mx, my = float(wp["map_xy"][0]), float(wp["map_xy"][1])
            myaw = float(wp["map_xy"][2]) if len(wp["map_xy"]) >= 3 else 0.0
        elif isinstance(wp.get("odom_xy"), (list, tuple)) and len(wp["odom_xy"]) >= 2:
            ox, oy = float(wp["odom_xy"][0]), float(wp["odom_xy"][1])
            nearest = min(
                rectified_poses,
                key=lambda rp: math.hypot(rp["odom_xy_yaw"][0] - ox, rp["odom_xy_yaw"][1] - oy),
            )
            local_tf = SE2Transform.from_list(nearest["local_t_map_odom"])
            mx, my = local_tf.apply_point([ox, oy])
            myaw = wrap_angle(float(wp["odom_xy"][2]) + local_tf.yaw) if len(wp["odom_xy"]) >= 3 else nearest["map_yaw"]
        elif _finite(wp.get("stamp_s")):
            nearest = min(rectified_poses, key=lambda rp: abs(rp["stamp_s"] - float(wp["stamp_s"])))
            mx, my, myaw = nearest["map_x"], nearest["map_y"], nearest["map_yaw"]
        else:
            raise ValueError(f"waypoint_missing_coordinates_or_stamp:{entity_id}")

        wn_id = f"poi_node_{idx + 1:02d}"
        nodes[wn_id] = [round(mx, 3), round(my, 3)]
        node_labels[wn_id] = name
        if traj_node_ids:
            closest_nid = min((nid for nid, _, _ in traj_node_ids), key=lambda nid: math.dist(nodes[nid], [mx, my]))
            d_link = round(math.dist(nodes[closest_nid], [mx, my]), 3)
            edges.append({
                "from": closest_nid,
                "to": wn_id,
                "surface": "indoor" if env == "indoor" else "paved",
                "steppable": 1.0,
                "width_m": corridor_width_m,
                "length_m": max(0.05, d_link),
            })

        base_stamp = max(1.0, float(rectified_poses[0]["stamp_s"]) + idx * 1.0)
        obs_pair = []
        for v_i, off_m in enumerate((-0.25, 0.25)):
            ev_ref = hashlib.sha256(f"{entity_id}:{v_i}:{mx:.3f}:{my:.3f}".encode("utf-8")).hexdigest()
            obs_pair.append({
                "frame": "map",
                "source_id": f"manual_hd.{entity_id}.v{v_i + 1}",
                "label": name,
                "source_kind": "fast_livo2_gnss_manual_hd",
                "evidence_ref": ev_ref,
                "stamp_s": round(base_stamp + v_i * 0.5, 3),
                "confidence": 0.98,
                "point": [round(mx, 3), round(my, 3)],
                "pose": [round(mx + off_m * math.cos(myaw), 3), round(my + off_m * math.sin(myaw), 3), round(wrap_angle(myaw), 4)],
                "environment": env,
                "zone": zone,
                "zone_label": zone_label,
                **({"aliases": aliases[:16]} if aliases else {}),
            })

        semantic_markers.append({
            "entity_id": entity_id,
            "name": name,
            "aliases": aliases,
            "anchor": [round(mx, 3), round(my, 3)],
            "entrance_pose": [round(mx, 3), round(my, 3), round(wrap_angle(myaw), 4)],
            "frame": "map",
            "environment": env,
            "zone": zone,
            "zone_label": zone_label,
            "state": "confirmed",
            "source_kind": "fast_livo2_gnss_manual_hd",
            "observations": obs_pair,
        })

    walk_graph = {
        "nodes": nodes,
        "node_labels": node_labels,
        "edges": edges,
        "structures": [],
        "bidirectional": True,
    }
    return walk_graph, semantic_markers


def compile_fastlivo2_gnss_hd_map(
    *,
    poses_odom: Sequence[dict[str, Any]],
    gnss_samples: Sequence[dict[str, Any]],
    calibration_record: Optional[dict[str, Any]] = None,
    require_verified_calibration: bool = True,
    points_livo_frame: Iterable[tuple[float, float, float]] = (),
    source_sensor: str = "front_mid360",
    waypoints: Sequence[dict[str, Any]] = (),
    structures: Sequence[dict[str, Any]] = (),
    origin_lla: Optional[Sequence[float]] = None,
    map_id: str = "outdoor-fastlivo2-hd-map",
    corridor_half_width_m: float = 1.80,
    tile_resolution_m: float = 0.15,
    tile_cells: int = 64,
    ceiling_cut_m: float = 1.85,
    obstacle_min_h_m: float = 0.18,
    locomotion_profile: str = "lingao_wheeled",
) -> dict[str, Any]:
    """Compile a geo-anchored FAST-LIVO2 + GNSS indoor/outdoor HD map package ready for `MapStore.publish`."""
    if "rear" in source_sensor.lower():
        raise ValueError("sensor_not_slam_eligible_for_global_map")
    if locomotion_profile not in LOCOMOTION_PROFILES:
        raise ValueError("invalid_locomotion_profile")

    cal_id = "nominal_uncalibrated"
    lever_xy = (-0.08, 0.0)
    if calibration_record is not None:
        validated_cal = validate_active_calibration_record(calibration_record)
        cal_id = validated_cal["calibration_revision"]
        gnss_ext = validated_cal.get("gnss_extrinsics")
        if require_verified_calibration and not gnss_ext:
            raise ValueError("verified_gnss_lever_arm_required")
        if isinstance(gnss_ext, dict) and isinstance(gnss_ext.get("lever_arm_m"), list):
            lever_xy = (float(gnss_ext["lever_arm_m"][0]), float(gnss_ext["lever_arm_m"][1]))
    elif require_verified_calibration:
        raise ValueError("verified_stage1_calibration_required")

    rect = rectify_manual_trajectory_with_gnss(
        poses_odom,
        gnss_samples,
        origin_lla=origin_lla,
        lever_arm_xy=lever_xy,
    )
    r_poses = rect["rectified_poses"]
    resolved_lla = rect["origin_lla"]

    walk_graph, markers = _build_auto_walk_graph(
        r_poses,
        waypoints,
        corridor_width_m=round(corridor_half_width_m * 2.0, 2),
    )
    if structures:
        walk_graph["structures"] = [dict(s) for s in structures]

    # Transform FAST-LIVO2 3D points (`camera_init` / `odom`) into rectified `map (ENU)` using nearest keyframe SE(2)
    # Build spatial subsample of keyframes for fast O(1)/O(K_sub) lookup
    kf_sub = r_poses[:: max(1, len(r_poses) // 96)]
    kf_tfs = [
        (rp["odom_xy_yaw"][0], rp["odom_xy_yaw"][1], SE2Transform.from_list(rp["local_t_map_odom"]))
        for rp in kf_sub
    ]

    rectified_pts_3d: list[tuple[float, float, float]] = []
    for px, py, pz in points_livo_frame:
        if not (_finite(px) and _finite(py) and _finite(pz)):
            continue
        _, _, tf_k = min(kf_tfs, key=lambda item: (item[0] - px) ** 2 + (item[1] - py) ** 2)
        mx, my = tf_k.apply_point([px, py])
        rectified_pts_3d.append((mx, my, float(pz)))

    # Compute full map bounds in `map (ENU)` with safety padding
    all_xs = [rp["map_x"] for rp in r_poses] + [m["anchor"][0] for m in markers]
    all_ys = [rp["map_y"] for rp in r_poses] + [m["anchor"][1] for m in markers]
    pad_m = max(6.0, corridor_half_width_m + 4.5)
    bx0 = math.floor((min(all_xs) - pad_m) / 1.0) * 1.0
    by0 = math.floor((min(all_ys) - pad_m) / 1.0) * 1.0
    bx1 = math.ceil((max(all_xs) + pad_m) / 1.0) * 1.0
    by1 = math.ceil((max(all_ys) + pad_m) / 1.0) * 1.0
    bounds = [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)]

    # Build sparse high-resolution (`tile_resolution_m` = 0.15m) HD tiles
    tile_span_m = tile_cells * tile_resolution_m
    tiles_cells: dict[tuple[int, int], list[int]] = {}
    tiles_terrain: dict[tuple[int, int], list[int]] = {}
    tiles_z: dict[tuple[int, int], dict[int, list[float]]] = {}

    def _ensure_tile(tx_idx: int, ty_idx: int) -> tuple[list[int], list[int]]:
        key = (tx_idx, ty_idx)
        if key not in tiles_cells:
            n_c = tile_cells * tile_cells
            tiles_cells[key] = [-1] * n_c
            tiles_terrain[key] = [TERRAIN_SMOOTH_PAVED] * n_c
        return tiles_cells[key], tiles_terrain[key]

    # The trajectory supplies topology. Occupancy requires an observation in the cell.
    for mx, my, mz in rectified_pts_3d:
        if not (bx0 <= mx < bx1 and by0 <= my < by1):
            continue
        cx_abs = math.floor((mx - bx0) / tile_resolution_m)
        cy_abs = math.floor((my - by0) / tile_resolution_m)
        t_ix, lx_i = divmod(cx_abs, tile_cells)
        t_iy, ly_i = divmod(cy_abs, tile_cells)
        _ensure_tile(t_ix, t_iy)
        z_map = tiles_z.setdefault((t_ix, t_iy), {})
        z_map.setdefault(ly_i * tile_cells + lx_i, []).append(mz)

    for key, z_map in tiles_z.items():
        c_arr = tiles_cells[key]
        t_arr = tiles_terrain[key]
        ground_local: dict[int, float] = {}
        cell_min_z: dict[int, float] = {}
        for c_idx, zs in z_map.items():
            zs.sort()
            cell_min_z[c_idx] = zs[max(0, int(0.10 * (len(zs) - 1)))]

        # Anchor tile ground elevation against nearest rectified robot base_foot Z so adjacent tiles
        # containing only distant vertical wall LiDAR hits (zero floor returns) still classify walls accurately!
        tile_cx = bx0 + (key[0] + 0.5) * tile_span_m
        tile_cy = by0 + (key[1] + 0.5) * tile_span_m
        nearest_rp = min(r_poses, key=lambda rp: math.hypot(rp["map_x"] - tile_cx, rp["map_y"] - tile_cy))
        pose_ground_z = float(nearest_rp.get("map_z", 0.0))

        block_ground: dict[tuple[int, int], float] = {}
        block_samples: dict[tuple[int, int], list[float]] = {}
        for c_idx, mz_min in cell_min_z.items():
            bx_i = (c_idx % tile_cells) // 16
            by_i = (c_idx // tile_cells) // 16
            block_samples.setdefault((bx_i, by_i), []).append(mz_min)
        all_tile_mins = sorted(cell_min_z.values())
        tile_ref_z = min(
            all_tile_mins[max(0, int(0.15 * (len(all_tile_mins) - 1)))] if all_tile_mins else pose_ground_z,
            pose_ground_z + 0.08,
        )
        for b_key, vals in block_samples.items():
            vals.sort()
            b_ref = vals[max(0, int(0.15 * (len(vals) - 1)))]
            block_ground[b_key] = min(b_ref, tile_ref_z + 0.25, pose_ground_z + 0.12)

        for c_idx, zs in z_map.items():
            bx_i = (c_idx % tile_cells) // 16
            by_i = (c_idx // tile_cells) // 16
            ref_g = min(cell_min_z[c_idx], block_ground.get((bx_i, by_i), tile_ref_z))
            low = [z for z in zs if (z - ref_g) < ceiling_cut_m]
            if any(z-ref_g >= obstacle_min_h_m for z in low):
                c_arr[c_idx] = 100
            elif any(abs(z-pose_ground_z) <= .12 and abs(z-ref_g) <= .12 for z in low):
                ground_local[c_idx] = cell_min_z[c_idx]
                c_arr[c_idx] = 0
        for c_idx, g_z in ground_local.items():
            if c_arr[c_idx] > 49:
                continue
            lx_i = c_idx % tile_cells
            ly_i = c_idx // tile_cells
            max_dz = 0.0
            for nx, ny in ((lx_i + 1, ly_i), (lx_i - 1, ly_i), (lx_i, ly_i + 1), (lx_i, ly_i - 1)):
                if 0 <= nx < tile_cells and 0 <= ny < tile_cells:
                    n_idx = ny * tile_cells + nx
                    if n_idx in ground_local and c_arr[n_idx] == 0:
                        max_dz = max(max_dz, abs(g_z - ground_local[n_idx]))
            if max_dz > 0.16:
                c_arr[c_idx] = 100
            elif max_dz > 0.055:
                t_arr[c_idx] = TERRAIN_CURB_STEP
            elif max_dz > 0.030:
                t_arr[c_idx] = TERRAIN_GRAVEL

    serialized_tiles = {
        f"{tx_i},{ty_i}": _encode_tile_arrays(tiles_cells[(tx_i, ty_i)], tiles_terrain[(tx_i, ty_i)])
        for (tx_i, ty_i) in sorted(tiles_cells)
    }
    hd_tiles_doc = {
        "schema_version": 1,
        "frame": "map",
        "origin_xy": [bx0, by0],
        "bounds": bounds,
        "tile_resolution_m": tile_resolution_m,
        "tile_cells": tile_cells,
        "occupancy_evidence": "observed_ground_v2",
        "tile_count": len(serialized_tiles),
        "tiles": serialized_tiles,
    }

    # 3) Build compact overview grid (`width * height <= 48,400`) for `MapStore` & UI atlas
    span_x = max(2.0, bx1 - bx0)
    span_y = max(2.0, by1 - by0)
    ov_res = max(tile_resolution_m, round(math.ceil(max(span_x, span_y) / 200.0 / 0.05) * 0.05, 2))
    ov_w = max(8, int(math.ceil(span_x / ov_res)))
    ov_h = max(8, int(math.ceil(span_y / ov_res)))
    ov_sub = extract_corridor_subgrid(
        hd_tiles_doc,
        bounds=bounds,
        corridor_bounds=bounds,
        locomotion_profile=locomotion_profile,
        frame="map",
        override_resolution_m=ov_res,
    )
    overview_grid = ov_sub["grid"]
    overview_layers = ov_sub["semantic_layers"]
    Grid(overview_grid)

    # A place label cannot supply evidence for the surface below its approach pose.
    ov_obj = Grid(overview_grid)
    for m in markers:
        m_idx = ov_obj.index(m["entrance_pose"][:2])
        if m_idx < 0 or overview_grid["cells"][m_idx] != 0:
            m.update(state="proposed", reason="entrance_clearance_unobserved")

    # 4) Extract indoor structural relocalization submap & anchors for NO_FIX indoor cold-boot relocalization!
    indoor_poses = [rp for rp in r_poses if not rp.get("gnss_covered", True)]
    indoor_markers = [m for m in markers if m.get("environment") == "indoor"]
    indoor_anchors: list[list[float]] = []
    for im in indoor_markers:
        indoor_anchors.append([im["entrance_pose"][0], im["entrance_pose"][1]])
    for ip in indoor_poses[:: max(1, len(indoor_poses) // 6)] if indoor_poses else []:
        pt = [round(ip["map_x"], 3), round(ip["map_y"], 3)]
        if all(math.dist(pt, a) >= 2.0 for a in indoor_anchors):
            indoor_anchors.append(pt)

    indoor_reloc_grid = None
    if indoor_anchors:
        ix0 = max(bx0, min(a[0] for a in indoor_anchors) - 8.0)
        iy0 = max(by0, min(a[1] for a in indoor_anchors) - 8.0)
        ix1 = min(bx1, max(a[0] for a in indoor_anchors) + 8.0)
        iy1 = min(by1, max(a[1] for a in indoor_anchors) + 8.0)
        if (ix1 - ix0) >= 2.0 and (iy1 - iy0) >= 2.0:
            indoor_reloc_grid = extract_corridor_subgrid(
                hd_tiles_doc,
                bounds=bounds,
                corridor_bounds=[ix0, iy0, ix1, iy1],
                locomotion_profile=locomotion_profile,
                frame="map",
                override_resolution_m=tile_resolution_m,
            )["grid"]

    stamp_ns = max(1, int(time.time() * 1_000_000_000))
    return {
        "map_id": map_id,
        "frame": "map",
        "enu_origin": resolved_lla,
        "bounds": bounds,
        "calibration_id": cal_id,
        "lever_arm_xy": [round(lever_xy[0], 4), round(lever_xy[1], 4)],
        "corridor_graph": True,
        "grid": overview_grid,
        "semantic_layers": overview_layers,
        "semantic": markers,
        "walk_graph": walk_graph,
        "structures": list(structures),
        "hd_tiles": hd_tiles_doc,
        "indoor_reloc_anchors": indoor_anchors[:16],
        "indoor_reloc_grid": indoor_reloc_grid,
        "rectification_summary": {
            "occupancy_evidence": "observed_ground_v2",
            "total_distance_m": rect["total_distance_m"],
            "gnss_anchor_count": rect["gnss_anchor_count"],
            "post_rectification_rms_m": rect["post_rectification_rms_m"],
            "global_t_map_odom": rect["global_t_map_odom"],
            "tile_count": len(serialized_tiles),
        },
        "stamp_ns": stamp_ns,
    }


def extract_corridor_subgrid(
    hd_tiles_doc: dict[str, Any],
    *,
    bounds: Sequence[float],
    corridor_bounds: Sequence[float],
    locomotion_profile: str = "lingao_wheeled",
    frame: str = "map",
    override_resolution_m: Optional[float] = None,
) -> dict[str, Any]:
    """Extract a bounded high-resolution 4-channel ROAM subgrid from sparse `hd_tiles` in < 2 ms."""
    ax0, ay0, ax1, ay1 = (float(v) for v in bounds[:4])
    cx0, cy0, cx1, cy1 = (float(v) for v in corridor_bounds[:4])
    x0 = max(ax0, min(cx0, cx1))
    y0 = max(ay0, min(cy0, cy1))
    x1 = min(ax1, max(cx0, cx1))
    y1 = min(ay1, max(cy0, cy1))
    if x1 - x0 < 1.2:
        mid_x = 0.5 * (x0 + x1)
        x0, x1 = max(ax0, mid_x - 1.0), min(ax1, mid_x + 1.0)
    if y1 - y0 < 1.2:
        mid_y = 0.5 * (y0 + y1)
        y0, y1 = max(ay0, mid_y - 1.0), min(ay1, mid_y + 1.0)

    tile_res = float(hd_tiles_doc["tile_resolution_m"])
    tile_cells = int(hd_tiles_doc["tile_cells"])
    tox, toy = (float(v) for v in hd_tiles_doc["origin_xy"][:2])
    encoded_tiles: dict[str, str] = hd_tiles_doc.get("tiles") or {}

    requested = override_resolution_m if _finite(override_resolution_m) else tile_res
    factor = max(1, math.ceil(requested / tile_res - 1e-9))
    while True:
        res = tile_res * factor
        ix0, iy0 = math.floor((x0-tox)/res), math.floor((y0-toy)/res)
        width = max(8, math.ceil((x1-tox)/res) - ix0)
        height = max(8, math.ceil((y1-toy)/res) - iy0)
        if width*height <= 32400:
            break
        factor = max(factor+1, math.ceil(factor*math.sqrt(width*height/32400)))
    gx0, gy0 = tox+ix0*res, toy+iy0*res
    cells = [-1]*(width*height)
    free_counts = [0]*(width*height)
    terrain = [TERRAIN_SMOOTH_PAVED]*(width*height)
    terrain_risk = {code:spec["risk"] for code,(_,spec) in TERRAIN_SPECS.items()}
    left, bottom = ix0*factor, iy0*factor
    right, top = left+width*factor, bottom+height*factor
    for key, encoded in encoded_tiles.items():
        tx,ty = map(int,key.split(","))
        x_base, y_base = tx*tile_cells, ty*tile_cells
        x_start, x_end = max(left,x_base), min(right,x_base+tile_cells)
        y_start, y_end = max(bottom,y_base), min(top,y_base+tile_cells)
        if x_start >= x_end or y_start >= y_end:
            continue
        occupancy, types = _decode_tile_arrays(encoded,tile_cells*tile_cells)
        for fy in range(y_start,y_end):
            out_row = (fy//factor-iy0)*width
            source_row = (fy-y_base)*tile_cells
            for fx in range(x_start,x_end):
                source = source_row+fx-x_base
                v = occupancy[source]
                if v < 0:
                    continue
                target = out_row+fx//factor-ix0
                if v > 49:
                    cells[target] = 100
                elif v == 0:
                    free_counts[target] += 1
                    if terrain_risk.get(types[source],1.) > terrain_risk.get(terrain[target],1.):
                        terrain[target] = types[source]
    for idx,count in enumerate(free_counts):
        if cells[idx] < 0 and count == factor*factor:
            cells[idx] = 0
    risk: list[float] = []
    trav: list[float] = []
    pref: list[float] = []
    step: list[float] = []
    vocab: dict[str, dict[str, float]] = {}

    for cell_val, terr_code in zip(cells,terrain):
        if cell_val > 49:
            risk.append(1.0)
            trav.append(0.0)
            pref.append(0.0)
            step.append(0.0)
        elif cell_val < 0:
            risk.append(0.34)
            trav.append(0.65)
            pref.append(0.35)
            step.append(0.80)
        else:
            tag, spec = TERRAIN_SPECS.get(terr_code, TERRAIN_SPECS[TERRAIN_SMOOTH_PAVED])
            vocab[tag] = dict(spec)
            risk.append(spec["risk"])
            trav.append(spec["traversable"])
            pref.append(spec["preferred"])
            step.append(spec["steppable"])

    grid = {
        "frame": frame,
        "origin": [round(gx0, 4), round(gy0, 4), 0.0],
        "width": width,
        "height": height,
        "resolution": res,
        "cells": cells,
    }
    stamp_ns = max(1, int(time.time() * 1_000_000_000))
    source_ref = hashlib.sha256(
        json.dumps([grid["origin"], width, height, res, locomotion_profile], separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    loc_id = locomotion_profile if locomotion_profile in LOCOMOTION_PROFILES else "lingao_wheeled"
    prof = LOCOMOTION_PROFILES[loc_id]
    layers = {
        "stamp_ns": stamp_ns,
        "valid_until_ns": stamp_ns + 7_200_000_000_000,
        "source_ref": source_ref,
        "locomotion_profile": loc_id,
        "min_steppable": prof["min_steppable"],
        "steppable_weight": prof["steppable_weight"],
        "vocabulary": vocab or {"paved_walkway": dict(TERRAIN_SPECS[TERRAIN_SMOOTH_PAVED][1])},
        "risk": risk,
        "traversable": trav,
        "preferred": pref,
        "steppable": step,
    }
    validate_semantic_layers(layers, len(cells), now_ns=stamp_ns)
    return {"grid": grid, "semantic_layers": layers}
