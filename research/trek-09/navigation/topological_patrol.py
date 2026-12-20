"""LLM-assisted and DSH-verified topological loop & zone coverage planner on unified scene graphs."""
from collections import deque
import heapq
from itertools import count
import json
import math
import os
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from edge_contracts.occupancy import finite
from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES

SURFACE_STEPPABLE = {
    "paved": 1.00,
    "indoor": 1.00,
    "survey_footpath": 0.96,
    "gravel": 0.74,
    "curb_step": 0.48,
    "steep_rough": 0.30,
}

TOPOLOGY_PATROL_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": ["perimeter_loop", "zone_coverage", "blocked_topology"],
        },
        "target_structure": {"type": "string", "maxLength": 96},
        "winding": {
            "type": "string",
            "enum": ["clockwise", "counter_clockwise", "auto"],
        },
        "ordered_nodes": {
            "type": "array",
            "minItems": 0,
            "maxItems": 24,
            "items": {"type": "string", "maxLength": 64},
        },
        "return_to_origin": {"type": "boolean"},
        "rationale": {"type": "string", "maxLength": 280},
    },
    "required": [
        "intent",
        "target_structure",
        "winding",
        "ordered_nodes",
        "return_to_origin",
        "rationale",
    ],
    "additionalProperties": False,
}

LOOP_QUERY_RE = re.compile(
    r"(?:绕(?:着)?[^，,。；;]{1,36}(?:转|跑|走|巡检|巡航|绕行)?\s*(?:一圈|一周|1圈))"
    r"|(?:(?:顺时针|逆时针)[^。；;]{0,20}(?:绕|环绕|跑|转))"
    r"|(?:环绕[^，,。；;]{1,32}(?:巡检|一圈|一周|跑一圈|转一圈|绕行))",
    re.I,
)
COVERAGE_QUERY_RE = re.compile(
    r"(?:(?:全区域|全域)?遍历(?:巡检|巡访|巡航)?)"
    r"|(?:(?:把|将)?[^，,。；;]{1,32}(?:所有|全部)(?:站点|地标|节点|点位)[^。；;]{0,16}(?:遍历|巡检|走遍|跑遍|巡访))"
    r"|(?:巡检[^，,。；;]{1,32}(?:所有|全部)(?:站点|地标|区域))",
    re.I,
)
ORIGIN_FROM_RE = re.compile(r"从\s*([^，,。；;]{2,24}?)\s*出发")
RETURN_TO_RE = re.compile(r"(?:再回|最后回(?:到)?|返回|回到)\s*([^，,。；;]{2,24}?)$")


def _norm(text):
    return "".join(unicodedata.normalize("NFKC", str(text or "")).casefold().split())


def is_topological_patrol_query(text):
    clean = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not clean:
        return False
    return bool(LOOP_QUERY_RE.search(clean) or COVERAGE_QUERY_RE.search(clean))


def parse_patrol_request(text):
    clean = unicodedata.normalize("NFKC", str(text or "")).strip().rstrip("。.!！")
    lower = clean.casefold()
    intent = "zone_coverage" if COVERAGE_QUERY_RE.search(clean) and not LOOP_QUERY_RE.search(clean) else "perimeter_loop"
    if "顺时针" in clean or "clockwise" in lower and "counter" not in lower:
        winding = "clockwise"
    elif "逆时针" in clean or "counter_clockwise" in lower or "counter-clockwise" in lower or "anticlockwise" in lower:
        winding = "counter_clockwise"
    else:
        winding = "auto"
    origin_m = ORIGIN_FROM_RE.search(clean)
    ret_m = RETURN_TO_RE.search(clean)
    origin_hint = origin_m.group(1).strip() if origin_m else None
    return_hint = ret_m.group(1).strip() if ret_m else None
    return_to_origin = bool(
        return_hint
        or re.search(r"再回|回到起点|返回起点|回原处|闭环返回", clean)
    )
    return {
        "query": clean,
        "intent": intent,
        "winding": winding,
        "origin_hint": origin_hint,
        "return_hint": return_hint,
        "return_to_origin": return_to_origin,
    }


def match_structure(query, structures):
    norm_q = _norm(query)
    best = None
    for item in structures or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        candidates = [item.get("name", ""), *item.get("aliases", []), item.get("id", "")]
        for cand in candidates:
            nc = _norm(cand)
            if nc and nc in norm_q:
                score = (len(nc), 1 if cand == item.get("name") else 0)
                if best is None or score > best[0]:
                    best = (score, item)
    return best[1] if best else None


def match_named_node(hint, walk_graph, semantic=None):
    if not hint:
        return None
    nh = _norm(hint)
    if not nh:
        return None
    nodes = (walk_graph or {}).get("nodes") or {}
    labels = (walk_graph or {}).get("node_labels") or {}
    if nh in {_norm(k): k for k in nodes}:
        for k in nodes:
            if _norm(k) == nh:
                return k
    best = None
    for nid, label in labels.items():
        if nid not in nodes:
            continue
        nl = _norm(label)
        if nl and (nl == nh or nl in nh or nh in nl):
            score = (2 if nl == nh else 1, len(nl))
            if best is None or score > best[0]:
                best = (score, nid)
    if best:
        return best[1]
    for marker in semantic or []:
        names = [marker.get("name", ""), *marker.get("aliases", [])]
        if any(_norm(n) == nh for n in names if n):
            anchor = marker.get("entrance_pose", marker.get("anchor", []))[:2]
            if len(anchor) == 2:
                nearest = min(nodes, key=lambda k: math.dist(nodes[k], anchor), default=None)
                if nearest and math.dist(nodes[nearest], anchor) <= 2.5:
                    return nearest
    return None


def _build_admissible_graph(walk_graph, min_steppable):
    raw_nodes = (walk_graph or {}).get("nodes") or {}
    nodes = {}
    for nid, pt in raw_nodes.items():
        if isinstance(pt, (list, tuple)) and len(pt) >= 2 and finite(pt[0]) and finite(pt[1]):
            nodes[str(nid)] = [float(pt[0]), float(pt[1])]
    adj = {nid: {} for nid in nodes}
    rejected_surfaces = set()
    for edge in (walk_graph or {}).get("edges") or []:
        u, v = str(edge.get("from", "")), str(edge.get("to", ""))
        if u not in nodes or v not in nodes or u == v:
            continue
        surf = str(edge.get("surface", "paved"))
        step = float(edge.get("steppable", SURFACE_STEPPABLE.get(surf, 1.0)))
        if step < min_steppable:
            rejected_surfaces.add(surf)
            continue
        dist = math.dist(nodes[u], nodes[v])
        prev = adj[u].get(v)
        if prev is None or dist < prev[0]:
            adj[u][v] = (dist, surf, step)
            adj[v][u] = (dist, surf, step)
    return nodes, adj, rejected_surfaces


def _shortest_node_path(adj, start_nid, goal_nid):
    if start_nid not in adj or goal_nid not in adj:
        return None, math.inf
    if start_nid == goal_nid:
        return [start_nid], 0.0
    serial = count()
    pq = [(0.0, next(serial), start_nid)]
    best = {start_nid: 0.0}
    parent = {}
    while pq:
        cost, _, curr = heapq.heappop(pq)
        if cost > best.get(curr, math.inf):
            continue
        if curr == goal_nid:
            chain = [curr]
            while chain[-1] != start_nid:
                chain.append(parent[chain[-1]])
            chain.reverse()
            return chain, cost
        for nxt, (w, _, _) in adj[curr].items():
            nc = cost + w
            if nc < best.get(nxt, math.inf):
                best[nxt] = nc
                parent[nxt] = curr
                heapq.heappush(pq, (nc, next(serial), nxt))
    return None, math.inf


def _segment_point_distance(a, b, p):
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    t = min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / denom)) if denom > 1e-12 else 0.0
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def compute_winding_metrics(points_xy, center_xy):
    """Compute signed winding angle (deg) around center_xy and Shoelace signed/unsigned area."""
    if len(points_xy) < 4:
        return {"winding_deg": 0.0, "signed_area_m2": 0.0, "enclosed_area_m2": 0.0, "min_center_clearance_m": 0.0}
    cx, cy = float(center_xy[0]), float(center_xy[1])
    total_rad = 0.0
    min_clear = math.inf
    for a, b in zip(points_xy, points_xy[1:]):
        min_clear = min(min_clear, _segment_point_distance(a, b, [cx, cy]))
        vax, vay = a[0] - cx, a[1] - cy
        vbx, vby = b[0] - cx, b[1] - cy
        if math.hypot(vax, vay) < 0.25 or math.hypot(vbx, vby) < 0.25:
            return {"winding_deg": 0.0, "signed_area_m2": 0.0, "enclosed_area_m2": 0.0, "min_center_clearance_m": 0.0}
        cross = vax * vby - vay * vbx
        dot = vax * vbx + vay * vby
        dtheta = math.atan2(cross, dot)
        total_rad += dtheta
    ring = list(points_xy)
    if math.dist(ring[0], ring[-1]) > 1e-6:
        ring.append(ring[0])
    shoelace2 = sum(p1[0] * p2[1] - p2[0] * p1[1] for p1, p2 in zip(ring, ring[1:]))
    signed_area = 0.5 * shoelace2
    raw_min_clear = 0.0 if math.isinf(min_clear) else float(min_clear)
    raw_w_deg = math.degrees(total_rad)
    return {
        "winding_deg": round(raw_w_deg, 2),
        "winding_deg_raw": raw_w_deg,
        "signed_area_m2": round(signed_area, 2),
        "enclosed_area_m2": round(abs(signed_area), 2),
        "enclosed_area_raw_m2": abs(signed_area),
        "min_center_clearance_m": round(raw_min_clear, 3),
        "min_center_clearance_raw_m": raw_min_clear,
    }


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a, b, p, eps=1e-9):
    return (min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps
            and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps)


def _segments_touch(a, b, c, d, eps=1e-9):
    """True when closed segments ab and cd share at least one point (proper crossing, touching or overlap)."""
    d1, d2, d3, d4 = _orient(c, d, a), _orient(c, d, b), _orient(a, b, c), _orient(a, b, d)
    if ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and ((d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)):
        return True
    return ((abs(d1) <= eps and _on_segment(c, d, a, eps)) or (abs(d2) <= eps and _on_segment(c, d, b, eps))
            or (abs(d3) <= eps and _on_segment(a, b, c, eps)) or (abs(d4) <= eps and _on_segment(a, b, d, eps)))


def _ring_self_intersects(ring_pts):
    """Closed ring [p0..pk == p0]: any two non-adjacent edges sharing a point makes the ring non-simple."""
    m = len(ring_pts) - 1
    for i in range(m):
        for j in range(i + 2, m):
            if i == 0 and j == m - 1:
                continue  # first and last edge share p0 legitimately
            if _segments_touch(ring_pts[i], ring_pts[i + 1], ring_pts[j], ring_pts[j + 1]):
                return True
    return False


def _absolute_sweep_deg(points_xy, center_xy):
    cx, cy = float(center_xy[0]), float(center_xy[1])
    total = 0.0
    for a, b in zip(points_xy, points_xy[1:]):
        vax, vay, vbx, vby = a[0] - cx, a[1] - cy, b[0] - cx, b[1] - cy
        total += abs(math.atan2(vax * vby - vay * vbx, vax * vbx + vay * vby))
    return math.degrees(total)


def _undirected_edges(seq):
    return [frozenset((u, v)) for u, v in zip(seq, seq[1:]) if u != v]


def _certify_single_simple_loop(seq, nodes_xy, center_xy):
    """SDD-066 AC-6/AC-7 certificate on one node sequence (expanded route or dispatched stops).

    "One loop around the structure" is accepted only when the route contains a node-simple,
    geometrically simple closed ring with winding number |w| == 1 whose edges are traversed exactly
    once, and the lead-in / lead-out parts neither re-use ring edges nor sweep a full turn.
    Returns ``(None, info)`` on success or ``(reason, info)`` on rejection.
    """
    ring_nodes, metrics = _extract_primary_cycle(seq, nodes_xy, center_xy)
    if ring_nodes is None:
        return "loop_not_closed", {"winding_deg": metrics["winding_deg"], "enclosed_area_m2": 0.0}
    w_deg = metrics["winding_deg"]
    w_deg_raw = metrics.get("winding_deg_raw", w_deg)
    info = {"ring_nodes": ring_nodes, "metrics": metrics, "winding_deg": w_deg,
            "enclosed_area_m2": metrics["enclosed_area_m2"]}
    raw_clearance = metrics.get("min_center_clearance_raw_m", metrics["min_center_clearance_m"])
    if abs(w_deg_raw) < 315.0 or metrics.get("enclosed_area_raw_m2", 0.0) < 40.0 or raw_clearance < 1.0:
        return "loop_does_not_enclose_structure", info
    if len(set(ring_nodes[:-1])) != len(ring_nodes) - 1:
        return "loop_not_simple", info
    route_m = compute_winding_metrics([nodes_xy[nid] for nid in seq], center_xy)
    route_w_deg = route_m["winding_deg"]
    route_w_raw = route_m.get("winding_deg_raw", route_w_deg)
    info["route_winding_deg"] = route_w_deg
    if abs(w_deg_raw) >= 405.0 or abs(route_w_raw - w_deg_raw) >= 180.0:
        return "loop_winds_more_than_once", info
    if _ring_self_intersects([nodes_xy[nid] for nid in ring_nodes]):
        return "loop_self_intersecting", info
    # Locate the ring inside seq to split lead-in / lead-out (first occurrence of the extracted window).
    k = len(ring_nodes)
    start = next(i for i in range(len(seq) - k + 1) if seq[i:i + k] == ring_nodes)
    prefix, suffix = seq[: start + 1], seq[start + k - 1:]
    ring_edges = set(_undirected_edges(ring_nodes))
    if any(e in ring_edges for e in _undirected_edges(prefix) + _undirected_edges(suffix)):
        return "loop_repeats_ring_edges", info
    for part in (prefix, suffix):
        if len(part) >= 2 and _absolute_sweep_deg([nodes_xy[nid] for nid in part], center_xy) >= 360.0:
            return "lead_path_circles_structure", info
    return None, info


def _extract_primary_cycle(node_seq, nodes_xy, center_xy):
    """Extract the strongest simple closed cycle [n_i ... n_j] (n_i == n_j) enclosing center_xy.

    Returns ``(None, metrics_of_open_route)`` when the route contains no closed sub-walk. The
    winding certificate is only defined for closed walks (sum of turning = 2*pi*w), so callers
    must reject open routes instead of evaluating the open-path turning angle (SDD-066 AC-6).
    """
    best = None
    n = len(node_seq)
    for i in range(n):
        for j in range(i + 3, n):
            if node_seq[i] != node_seq[j]:
                continue
            sub = node_seq[i : j + 1]
            is_simple = len(set(sub[:-1])) == len(sub) - 1
            pts = [nodes_xy[nid] for nid in sub]
            metrics = compute_winding_metrics(pts, center_xy)
            score = (1 if is_simple else 0, abs(metrics["winding_deg"]), metrics["enclosed_area_m2"])
            if best is None or score > best[0]:
                best = (score, sub, metrics)
    if best is None:
        pts = [nodes_xy[nid] for nid in node_seq] if len(node_seq) >= 4 else []
        return None, compute_winding_metrics(pts, center_xy)
    return best[1], best[2]


def verify_topological_plan(
    candidate,
    *,
    walk_graph,
    target_structure,
    min_steppable=0.70,
    requested_intent="perimeter_loop",
    requested_winding="auto",
    return_node=None,
):
    """Deterministic safety & geometry gate for LLM-proposed or graph-solved node sequences."""
    if not isinstance(candidate, dict):
        return {"admitted": False, "reason": "invalid_plan_object"}
    raw_seq = candidate.get("ordered_nodes")
    if not isinstance(raw_seq, list) or not 2 <= len(raw_seq) <= 32:
        return {"admitted": False, "reason": "ordered_nodes_empty_or_exceeds_budget"}
    nodes, adj, rejected_surfaces = _build_admissible_graph(walk_graph, min_steppable)
    for nid in raw_seq:
        if not isinstance(nid, str) or nid not in nodes:
            return {"admitted": False, "reason": f"unknown_topology_node:{nid}"}

    # Expand multi-hop transitions along shortest admissible edges so every step is walk_graph-connected
    expanded = [raw_seq[0]]
    total_len_m = 0.0
    for u, v in zip(raw_seq, raw_seq[1:]):
        if u == v:
            continue
        hop_chain, hop_cost = _shortest_node_path(adj, u, v)
        if hop_chain is None:
            return {
                "admitted": False,
                "reason": f"disconnected_or_terrain_blocked:{u}->{v}",
                "rejected_surfaces": sorted(rejected_surfaces),
            }
        expanded.extend(hop_chain[1:])
        total_len_m += hop_cost

    if return_node and return_node in nodes and expanded[-1] != return_node:
        ret_chain, ret_cost = _shortest_node_path(adj, expanded[-1], return_node)
        if ret_chain is None:
            return {"admitted": False, "reason": f"return_origin_unreachable:{return_node}"}
        expanded.extend(ret_chain[1:])
        total_len_m += ret_cost

    if requested_intent == "zone_coverage":
        cov_nodes = [nid for nid in (target_structure.get("coverage_nodes") or []) if nid in nodes]
        if not cov_nodes:
            return {"admitted": False, "reason": "structure_has_no_coverage_nodes"}
        missing = [nid for nid in cov_nodes if nid not in set(expanded)]
        if missing:
            return {"admitted": False, "reason": f"coverage_incomplete:{','.join(missing)}"}
        return {
            "admitted": True,
            "intent": "zone_coverage",
            "winding": "auto",
            "ordered_nodes": _compact_stops(expanded, preserve=set(cov_nodes) | ({return_node} if return_node else set())),
            "expanded_nodes": expanded,
            "winding_deg": 0.0,
            "enclosed_area_m2": 0.0,
            "planned_length_m": round(total_len_m, 2),
        }

    center = target_structure.get("center")
    if not (isinstance(center, (list, tuple)) and len(center) == 2):
        return {"admitted": False, "reason": "structure_missing_center"}
    reason, info = _certify_single_simple_loop(expanded, nodes, center)
    if reason is not None:
        # Open walks, non-simple or self-intersecting rings, |w| != 1, re-used ring edges and lead paths
        # that circle the structure are not "one loop" (SDD-066 AC-6 / AC-7).
        out = {"admitted": False, "reason": reason, "winding_deg": info.get("winding_deg", 0.0),
               "enclosed_area_m2": info.get("enclosed_area_m2", 0.0)}
        if "route_winding_deg" in info:
            out["route_winding_deg"] = info["route_winding_deg"]
        return out
    ring_nodes, metrics = info["ring_nodes"], info["metrics"]
    w_deg = metrics["winding_deg"]
    s_area = metrics["signed_area_m2"]
    area = metrics["enclosed_area_m2"]
    route_w_deg = info["route_winding_deg"]
    actual_winding = "clockwise" if w_deg < 0 and s_area < 0 else ("counter_clockwise" if w_deg > 0 and s_area > 0 else "self_intersecting")
    if actual_winding == "self_intersecting":
        return {"admitted": False, "reason": "loop_self_intersecting"}
    if requested_winding in ("clockwise", "counter_clockwise") and actual_winding != requested_winding:
        return {
            "admitted": False,
            "reason": f"winding_mismatch:expected_{requested_winding}_got_{actual_winding}",
            "winding_deg": w_deg,
        }
    preserve = set(ring_nodes) | {expanded[0], expanded[-1]}
    if return_node:
        preserve.add(return_node)
    compact = _compact_stops(expanded, preserve=preserve)
    if len(compact) > 24:
        # Subsample interior ring stations evenly while preserving closure and winding >= 315 deg
        compact = _downsample_ring_stops(compact, nodes, center, max_stops=24)
    # The compacted stop list is what is actually dispatched: certify it again on its own geometry.
    d_reason, d_info = _certify_single_simple_loop(compact, nodes, center)
    if d_reason is not None:
        return {
            "admitted": False,
            "reason": f"dispatched_stops_not_certified:{d_reason}",
            "winding_deg": w_deg,
            "dispatched_winding_deg": d_info.get("winding_deg", 0.0),
        }
    return {
        "admitted": True,
        "intent": "perimeter_loop",
        "winding": actual_winding,
        "ordered_nodes": compact,
        "expanded_nodes": expanded,
        "ring_nodes": ring_nodes,
        "winding_deg": w_deg,
        "route_winding_deg": route_w_deg,
        "dispatched_winding_deg": d_info["winding_deg"],
        "loop_certificate": "closed_simple_single_loop.v2",
        "signed_area_m2": s_area,
        "enclosed_area_m2": area,
        "planned_length_m": round(total_len_m, 2),
    }


def _compact_stops(expanded, *, preserve):
    out = []
    for idx, nid in enumerate(expanded):
        if idx == 0 or idx == len(expanded) - 1 or nid in preserve:
            if not out or out[-1] != nid:
                out.append(nid)
    return out


def _downsample_ring_stops(seq, nodes, center, *, max_stops=24):
    if len(seq) <= max_stops:
        return seq
    head, tail = seq[0], seq[-1]
    body = seq[1:-1]
    step = math.ceil(len(body) / (max_stops - 2))
    kept = [head, *body[::step], tail]
    if compute_winding_metrics([nodes[n] for n in kept], center)["enclosed_area_m2"] > 0:
        return kept
    return seq[:max_stops]


def _find_enclosing_cycle_on_graph(nodes, adj, center, desired_winding):
    """Angle-lifted shortest cycle search on the planar topological graph around center."""
    cx, cy = float(center[0]), float(center[1])
    local_nodes = [nid for nid, pt in nodes.items() if 1.5 <= math.hypot(pt[0] - cx, pt[1] - cy) <= 135.0 and adj.get(nid)]
    if len(local_nodes) < 3:
        return None
    best_cycle = None
    for root in local_nodes:
        # State: (node_id), tracking shortest simple-ish walk via parent tree with cumulative dtheta
        serial = count()
        pq = [(0.0, next(serial), root, 0.0, (root,))]
        visited_best = {(root, 0): 0.0}
        while pq:
            cost, _, curr, sum_rad, chain = heapq.heappop(pq)
            if cost > 900.0 or len(chain) > 20:
                continue
            if best_cycle is not None and cost >= best_cycle[0]:
                break
            a = nodes[curr]
            for nxt, (w, _, _) in adj[curr].items():
                if len(chain) >= 2 and nxt == chain[-2]:
                    continue
                b = nodes[nxt]
                if _segment_point_distance(a, b, [cx, cy]) < 1.2:
                    continue
                dtheta = math.atan2(
                    (a[0] - cx) * (b[1] - cy) - (a[1] - cy) * (b[0] - cx),
                    (a[0] - cx) * (b[0] - cx) + (a[1] - cy) * (b[1] - cy),
                )
                n_rad = sum_rad + dtheta
                n_cost = cost + w
                if nxt == root and len(chain) >= 3 and abs(n_rad) >= math.radians(315.0):
                    cyc = [*chain, root]
                    metrics = compute_winding_metrics([nodes[n] for n in cyc], center)
                    w_dir = "clockwise" if metrics["winding_deg"] < 0 and metrics["signed_area_m2"] < 0 else (
                        "counter_clockwise" if metrics["winding_deg"] > 0 and metrics["signed_area_m2"] > 0 else "invalid"
                    )
                    if w_dir in ("clockwise", "counter_clockwise") and metrics.get("enclosed_area_raw_m2", 0.0) >= 40.0:
                        if desired_winding in ("auto", w_dir):
                            if best_cycle is None or n_cost < best_cycle[0]:
                                best_cycle = (n_cost, cyc, w_dir)
                    continue
                if nxt in chain[1:]:
                    continue
                bucket = round(n_rad / (math.pi / 3.0))
                state_key = (nxt, bucket)
                if n_cost < visited_best.get(state_key, math.inf):
                    visited_best[state_key] = n_cost
                    heapq.heappush(pq, (n_cost, next(serial), nxt, n_rad, (*chain, nxt)))
    return best_cycle[1] if best_cycle else None


def _nearest_graph_node(nodes, adj, xy_pt):
    reachable = [nid for nid in nodes if adj.get(nid)] or list(nodes)
    if not reachable:
        return None
    return min(reachable, key=lambda nid: math.dist(nodes[nid], xy_pt))


def solve_topological_patrol_deterministic(
    *,
    query,
    walk_graph,
    structures,
    start_xy,
    semantic=None,
    min_steppable=0.70,
):
    parsed = parse_patrol_request(query)
    target = match_structure(query, structures)
    if target is None:
        known_structs = [s.get("name") for s in (structures or []) if s.get("name")]
        return {
            "state": "blocked",
            "boundary_kind": "unknown_structure",
            "reason": f"未在统一拓扑场景图中找到与「{query}」匹配的建筑或园区实体",
            "suggestions": [
                "未向底盘下发任何运动指令；请指定已建模建筑/园区名称（如教学楼、八道运动场、前广场园区）",
            ],
            "candidate_commands": [f"绕着{name}转一圈" for name in known_structs[:4]],
        }

    nodes, adj, rejected_surfaces = _build_admissible_graph(walk_graph, min_steppable)
    origin_nid = match_named_node(parsed["origin_hint"], walk_graph, semantic) or _nearest_graph_node(nodes, adj, start_xy)
    return_nid = match_named_node(parsed["return_hint"], walk_graph, semantic)
    if parsed["return_to_origin"] and return_nid is None:
        return_nid = origin_nid

    if parsed["intent"] == "zone_coverage":
        cov = [nid for nid in (target.get("coverage_nodes") or target.get("perimeter_nodes") or []) if nid in nodes]
        if not cov:
            return {
                "state": "blocked",
                "boundary_kind": "topology_loop_disconnected",
                "reason": f"「{target['name']}」尚未登记可遍历巡检的拓扑节点集合",
                "suggestions": ["请先对该区域执行自主探索或补充区域节点标注"],
                "candidate_commands": [],
            }
        curr = origin_nid if origin_nid in nodes else cov[0]
        remaining = list(dict.fromkeys(cov))
        ordered = [curr] if curr in remaining else []
        if curr in remaining:
            remaining.remove(curr)
        while remaining:
            best_next = None
            for cand in remaining:
                _, d = _shortest_node_path(adj, curr, cand)
                if math.isfinite(d) and (best_next is None or d < best_next[0]):
                    best_next = (d, cand)
            if best_next is None:
                return {
                    "state": "blocked",
                    "boundary_kind": "topology_loop_disconnected",
                    "reason": f"「{target['name']}」存在断连或越障受限节点（{remaining[0]}），无法完成全区域遍历",
                    "rejected_surfaces": sorted(rejected_surfaces),
                    "suggestions": ["未下发任何运动指令；请检查路网连通性或底盘越障配置"],
                    "candidate_commands": [],
                }
            curr = best_next[1]
            ordered.append(curr)
            remaining.remove(curr)
        if origin_nid and ordered[0] != origin_nid:
            ordered = [origin_nid, *ordered]
        if return_nid and ordered[-1] != return_nid:
            ordered.append(return_nid)
        ver = verify_topological_plan(
            {"ordered_nodes": ordered},
            walk_graph=walk_graph,
            target_structure=target,
            min_steppable=min_steppable,
            requested_intent="zone_coverage",
            return_node=return_nid,
        )
        if not ver["admitted"]:
            return {
                "state": "blocked",
                "boundary_kind": "topology_loop_disconnected",
                "reason": f"「{target['name']}」区域遍历未通过拓扑连通核验：{ver['reason']}",
                "suggestions": ["未下发任何运动指令；请核对区域可通行边"],
                "candidate_commands": [],
            }
        return {
            "state": "resolved",
            "target_structure": target,
            "parsed": parsed,
            "origin_node": origin_nid,
            "return_node": return_nid,
            "verification": ver,
            "rationale": (
                f"按最近邻最短路策略规划「{target['name']}」全区域 {len(cov)} 个拓扑站点遍历序列"
                + (f"，最后返回 {return_nid}" if return_nid else "")
            ),
        }

    # Perimeter loop resolution
    desired_w = parsed["winding"]
    ring = None
    declared = [nid for nid in (target.get("perimeter_nodes") or []) if nid in nodes]
    if len(declared) >= 3:
        for seq_try in ([*declared, declared[0]], [*reversed(declared), declared[-1]]):
            ver_try = verify_topological_plan(
                {"ordered_nodes": seq_try},
                walk_graph=walk_graph,
                target_structure=target,
                min_steppable=min_steppable,
                requested_intent="perimeter_loop",
                requested_winding=desired_w if desired_w != "auto" else "clockwise",
            )
            if ver_try["admitted"]:
                ring = list(seq_try[:-1])
                break
        if ring is None and desired_w == "auto":
            for seq_try in ([*declared, declared[0]], [*reversed(declared), declared[-1]]):
                ver_try = verify_topological_plan(
                    {"ordered_nodes": seq_try},
                    walk_graph=walk_graph,
                    target_structure=target,
                    min_steppable=min_steppable,
                    requested_intent="perimeter_loop",
                    requested_winding="auto",
                )
                if ver_try["admitted"]:
                    ring = list(seq_try[:-1])
                    break

    if ring is None:
        cyc = _find_enclosing_cycle_on_graph(nodes, adj, target["center"], desired_w)
        if cyc is not None:
            ring = list(cyc[:-1])

    if not ring:
        surf_note = f"（受限地形：{'、'.join(sorted(rejected_surfaces))}）" if rejected_surfaces else ""
        alt_name = "教学楼" if target["id"] != "building.teaching" else "八道运动场"
        return {
            "state": "blocked",
            "boundary_kind": "topology_loop_disconnected",
            "target_structure": target,
            "reason": (
                f"拓扑闭环不可达：围绕「{target['name']}」（中心 {target['center']}）不存在满足闭环包围角 ≥315° 的可通行步道环线{surf_note}，已零误动作拦截"
            ),
            "rejected_surfaces": sorted(rejected_surfaces),
            "suggestions": [
                f"未向底盘下发任何速度指令；「{target['name']}」周边仅存在单侧或断头步道，无法形成闭合绕行环",
                "可改为单点抵近巡视，或对具备完整外围环道的建筑（如教学楼、八道运动场）下发环绕指令",
            ],
            "candidate_commands": [f"顺时针绕着{alt_name}转一圈", "遍历巡检前广场园区"],
        }

    # Rotate ring so entry node minimizes graph travel distance from origin_nid / start_xy
    best_idx = 0
    best_approach = math.inf
    for idx, rn in enumerate(ring):
        if origin_nid and origin_nid in nodes:
            _, d = _shortest_node_path(adj, origin_nid, rn)
        else:
            d = math.dist(start_xy, nodes[rn])
        if d < best_approach:
            best_approach = d
            best_idx = idx
    rotated = [*ring[best_idx:], *ring[:best_idx], ring[best_idx]]
    if origin_nid and math.isfinite(best_approach) and origin_nid != rotated[0] and parsed["origin_hint"]:
        rotated = [origin_nid, *rotated]
    elif origin_nid and math.dist(start_xy, nodes[rotated[0]]) > 3.0 and not math.isfinite(_shortest_node_path(adj, origin_nid, rotated[0])[1]):
        return {
            "state": "blocked",
            "boundary_kind": "topology_loop_disconnected",
            "target_structure": target,
            "reason": f"当前机体所在路网节点（{origin_nid}）与「{target['name']}」外围环道不连通",
            "suggestions": ["未下发任何运动指令；请核对起点与目标建筑外围路网的连通边"],
            "candidate_commands": [],
        }
    if return_nid and rotated[-1] != return_nid:
        rotated.append(return_nid)

    ver = verify_topological_plan(
        {"ordered_nodes": rotated},
        walk_graph=walk_graph,
        target_structure=target,
        min_steppable=min_steppable,
        requested_intent="perimeter_loop",
        requested_winding=desired_w,
        return_node=return_nid,
    )
    if not ver["admitted"]:
        return {
            "state": "blocked",
            "boundary_kind": "topology_loop_disconnected",
            "target_structure": target,
            "reason": f"围绕「{target['name']}」的候选环路未通过 DSH 有向环绕核验（{ver['reason']}）",
            "suggestions": ["未下发任何运动指令；请检查建筑外围步道是否完整闭合"],
            "candidate_commands": [],
        }
    w_cn = "顺时针" if ver["winding"] == "clockwise" else "逆时针"
    return {
        "state": "resolved",
        "target_structure": target,
        "parsed": parsed,
        "origin_node": origin_nid,
        "return_node": return_nid,
        "verification": ver,
        "rationale": (
            f"基于统一拓扑图求得围绕「{target['name']}」的{w_cn}闭合环路（共 {len(ver['ordered_nodes'])} 个锚点，"
            f"环绕角 {ver['winding_deg']:.1f}°，包围面积 {ver['enclosed_area_m2']:.0f} m²）"
        ),
    }


def _call_llm_topology_planner(*, llm_url, llm_model, query, structures, walk_graph, start_xy, origin_node, min_steppable, timeout_s=20.0):
    nodes, adj, _ = _build_admissible_graph(walk_graph, min_steppable)
    labels = (walk_graph or {}).get("node_labels") or {}
    target_guess = match_structure(query, structures)
    # Filter graph neighborhood so prompt stays compact and focused while preserving full connectivity around target
    relevant_nodes = set(nodes)
    if target_guess and len(nodes) > 28:
        cx, cy = target_guess.get("center", [0.0, 0.0])
        keep = {
            nid for nid, pt in nodes.items()
            if math.hypot(pt[0] - cx, pt[1] - cy) <= 135.0
            or math.hypot(pt[0] - start_xy[0], pt[1] - start_xy[1]) <= 45.0
        }
        keep.update(target_guess.get("perimeter_nodes") or [])
        keep.update(target_guess.get("coverage_nodes") or [])
        if origin_node:
            keep.add(origin_node)
        if len(keep) >= 4:
            relevant_nodes = keep

    compact_nodes = [
        {"id": nid, "xy": [round(nodes[nid][0], 2), round(nodes[nid][1], 2)],
         **({"label": labels[nid]} if nid in labels else {})}
        for nid in sorted(relevant_nodes)
    ]
    compact_edges = []
    seen_pairs = set()
    for u in sorted(relevant_nodes):
        for v, (dist, surf, _) in sorted(adj.get(u, {}).items()):
            if v not in relevant_nodes or (v, u) in seen_pairs:
                continue
            seen_pairs.add((u, v))
            compact_edges.append({"u": u, "v": v, "m": round(dist, 1), "s": surf})

    compact_structures = [
        {
            "id": s["id"],
            "name": s["name"],
            "aliases": s.get("aliases", [])[:4],
            "kind": s.get("kind", "building"),
            "center": s.get("center"),
            "perimeter_nodes": [n for n in s.get("perimeter_nodes", []) if n in relevant_nodes],
            "coverage_nodes": [n for n in s.get("coverage_nodes", []) if n in relevant_nodes],
        }
        for s in (structures or [])
    ]

    sys_prompt = (
        "你是移动机器人统一拓扑场景图规划器（DSH 架构：你只输出已登记拓扑节点 ID 序列，严禁编造坐标或不存在的节点）。\n"
        "坐标系：x 向东(+East)，y 向北(+North)。\n"
        "环绕规则：\n"
        "1. 顺时针(clockwise)：围绕建筑中心按 东->南->西->北->东 顺序闭合（有向面积 < 0，累积环绕角约 -360°）。\n"
        "2. 逆时针(counter_clockwise)：围绕建筑中心按 南->东->北->西->南（或 东->北->西->南->东）顺序闭合（有向面积 > 0，累积环绕角约 +360°）。\n"
        "3. perimeter_loop 的 ordered_nodes 必须在环路入口节点首尾闭合（例如 [entry, ..., entry]）；若用户要求从某起点出发并最终返回该起点（如教学楼门厅），请将起点放在序列首尾（[origin, entry, ..., entry, origin]）。\n"
        "4. 若目标建筑周边只有断头折线、没有可包围建筑中心的闭合环路，必须返回 intent='blocked_topology' 且 ordered_nodes=[]。\n"
        "5. rationale 用简明中文说明所选环绕方向、关键方位节点与闭环依据（不超过120字）。"
    )
    user_payload = {
        "user_instruction": query,
        "robot_xy": [round(float(start_xy[0]), 2), round(float(start_xy[1]), 2)],
        "nearest_node": origin_node,
        "min_steppable": round(float(min_steppable), 2),
        "structures": compact_structures,
        "nodes": compact_nodes,
        "admissible_edges": compact_edges,
    }
    req_body = {
        "model": llm_model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))},
        ],
        "stream": False,
        "format": TOPOLOGY_PATROL_SCHEMA,
        "options": {"temperature": 0, "num_predict": 768},
    }
    if "qwen3" in llm_model.lower() and "instruct" not in llm_model.lower():
        req_body["think"] = False
    raw_req = json.dumps(req_body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    http_req = Request(
        llm_url.rstrip("/") + "/api/chat",
        data=raw_req,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(http_req, timeout=timeout_s) as resp:
        raw_reply = json.loads(resp.read(262144))
    content = ((raw_reply.get("message") or {}).get("content") or raw_reply.get("response") or "").strip()
    parsed_json = json.loads(content)
    if not isinstance(parsed_json, dict):
        raise ValueError("llm_reply_not_object")
    return parsed_json


def _materialize_waypoints(ordered_nodes, walk_graph, semantic):
    nodes = (walk_graph or {}).get("nodes") or {}
    labels = (walk_graph or {}).get("node_labels") or {}
    by_xy = {}
    for m in semantic or []:
        if m.get("state") == "confirmed" and isinstance(m.get("entrance_pose"), list):
            pt = m["entrance_pose"][:2]
            by_xy[(round(pt[0], 2), round(pt[1], 2))] = m
    stops = []
    total = len(ordered_nodes)
    for idx, nid in enumerate(ordered_nodes):
        xy_pt = [float(nodes[nid][0]), float(nodes[nid][1])]
        matched_marker = by_xy.get((round(xy_pt[0], 2), round(xy_pt[1], 2)))
        if matched_marker is None:
            for m in semantic or []:
                if m.get("state") == "confirmed" and math.dist(m["entrance_pose"][:2], xy_pt) <= 0.45:
                    matched_marker = m
                    break
        name = (matched_marker["name"] if matched_marker else labels.get(nid) or nid)
        stops.append({
            "index": idx + 1,
            "node_id": nid,
            "entity_id": matched_marker["entity_id"] if matched_marker else f"topology.node.{nid}",
            "name": name + ("（闭环终点）" if idx == total - 1 and total > 2 and nid == ordered_nodes[0] else ""),
            "base_name": name,
            "zone_label": (matched_marker.get("zone_label") if matched_marker else "拓扑环路锚点") or "拓扑环路锚点",
            "environment": (matched_marker.get("environment") if matched_marker else "outdoor") or "outdoor",
            "goal": xy_pt,
        })
    return stops


def plan_topological_patrol(body):
    """HTTP service handler for planning.topological_patrol."""
    query = str(body.get("query") or "").strip()
    walk_graph = body.get("walk_graph")
    if not query or not isinstance(walk_graph, dict):
        raise ValueError("invalid_topological_patrol_request")
    structures = body.get("structures") or walk_graph.get("structures") or []
    semantic = body.get("semantic") or []
    pose = body.get("pose") or [0.0, 0.0]
    if not (isinstance(pose, list) and len(pose) == 2 and all(finite(v) for v in pose)):
        raise ValueError("invalid_patrol_pose")
    loc_id = body.get("locomotion_profile") or "lingao_wheeled"
    prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
    min_steppable = float(body.get("min_steppable", prof["min_steppable"]))

    det = solve_topological_patrol_deterministic(
        query=query,
        walk_graph=walk_graph,
        structures=structures,
        start_xy=pose,
        semantic=semantic,
        min_steppable=min_steppable,
    )

    llm_url = str(body.get("llm_url") if "llm_url" in body else os.environ.get("EDGE_TOPOLOGY_LLM_URL", "")).strip()
    llm_model = str(body.get("llm_model") if "llm_model" in body else os.environ.get("EDGE_TOPOLOGY_LLM_MODEL", "deepseek-flash")).strip()
    allow_fallback = bool(body.get("allow_deterministic_fallback", True))

    parsed = parse_patrol_request(query)
    target = match_structure(query, structures)
    nodes, adj, _ = _build_admissible_graph(walk_graph, min_steppable)
    origin_nid = match_named_node(parsed["origin_hint"], walk_graph, semantic) or _nearest_graph_node(nodes, adj, pose)
    return_nid = match_named_node(parsed["return_hint"], walk_graph, semantic)
    if parsed["return_to_origin"] and return_nid is None:
        return_nid = origin_nid

    llm_error = None
    if llm_url and target is not None:
        try:
            llm_reply = _call_llm_topology_planner(
                llm_url=llm_url,
                llm_model=llm_model,
                query=query,
                structures=structures,
                walk_graph=walk_graph,
                start_xy=pose,
                origin_node=origin_nid,
                min_steppable=min_steppable,
                timeout_s=float(body.get("llm_timeout_s", 20.0)),
            )
            if llm_reply.get("intent") == "blocked_topology":
                if det["state"] == "blocked":
                    return {
                        "status": "ok",
                        "state": "blocked",
                        "engine": llm_model,
                        "llm_verified": True,
                        "boundary_kind": det.get("boundary_kind", "topology_loop_disconnected"),
                        "reason": det["reason"],
                        "rationale": llm_reply.get("rationale") or det["reason"],
                        "suggestions": det.get("suggestions", []),
                        "candidate_commands": det.get("candidate_commands", []),
                    }
                llm_error = "llm_claimed_blocked_on_connected_ring"
            else:
                ver_llm = verify_topological_plan(
                    llm_reply,
                    walk_graph=walk_graph,
                    target_structure=target,
                    min_steppable=min_steppable,
                    requested_intent=parsed["intent"],
                    requested_winding=parsed["winding"],
                    return_node=return_nid,
                )
                if ver_llm["admitted"]:
                    stops = _materialize_waypoints(ver_llm["ordered_nodes"], walk_graph, semantic)
                    return {
                        "status": "ok",
                        "state": "resolved",
                        "engine": llm_model,
                        "llm_verified": True,
                        "intent": ver_llm["intent"],
                        "target_structure": {"id": target["id"], "name": target["name"], "center": target.get("center")},
                        "winding": ver_llm["winding"],
                        "winding_deg": ver_llm["winding_deg"],
                        "enclosed_area_m2": ver_llm["enclosed_area_m2"],
                        "planned_length_m": ver_llm["planned_length_m"],
                        "ordered_nodes": ver_llm["ordered_nodes"],
                        "stops": stops,
                        "rationale": llm_reply.get("rationale") or det.get("rationale", ""),
                    }
                llm_error = f"dsh_rejected_llm_nodes:{ver_llm['reason']}"
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            llm_error = f"llm_unavailable:{type(exc).__name__}"

    if det["state"] == "blocked":
        return {
            "status": "ok",
            "state": "blocked",
            "engine": f"dsh_gate({llm_model})" if llm_error else "deterministic_graph",
            "llm_verified": False,
            **({"llm_audit": llm_error} if llm_error else {}),
            "boundary_kind": det.get("boundary_kind", "topology_loop_disconnected"),
            "reason": det["reason"],
            "suggestions": det.get("suggestions", []),
            "candidate_commands": det.get("candidate_commands", []),
        }

    if llm_error and not allow_fallback:
        return {
            "status": "ok",
            "state": "blocked",
            "engine": llm_model,
            "llm_verified": False,
            "llm_audit": llm_error,
            "boundary_kind": "topology_llm_rejected",
            "reason": f"LLM 拓扑输出未通过 DSH 几何环绕核验且已禁用回退：{llm_error}",
            "suggestions": ["检查模型输出或启用确定性图论回退求解器"],
            "candidate_commands": [],
        }

    ver = det["verification"]
    target_obj = det["target_structure"]
    stops = _materialize_waypoints(ver["ordered_nodes"], walk_graph, semantic)
    engine_tag = f"fallback_from_llm({llm_model})" if llm_error else "deterministic_graph"
    return {
        "status": "ok",
        "state": "resolved",
        "engine": engine_tag,
        "llm_verified": False,
        **({"llm_audit": llm_error} if llm_error else {}),
        "intent": ver["intent"],
        "target_structure": {"id": target_obj["id"], "name": target_obj["name"], "center": target_obj.get("center")},
        "winding": ver["winding"],
        "winding_deg": ver["winding_deg"],
        "enclosed_area_m2": ver["enclosed_area_m2"],
        "planned_length_m": ver["planned_length_m"],
        "ordered_nodes": ver["ordered_nodes"],
        "stops": stops,
        "rationale": det["rationale"],
    }
