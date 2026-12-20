"""Pure deterministic survey query, frame-alignment, and topological route helpers (SDD-094).

Extracted from ``exploration/survey_session.py`` to separate stateless geometry,
coordinate/tour parsing, SE(2) alignment validation, and walk-graph routing from
the durable ``Survey`` state machine. Zero ``rclpy`` imports.
"""
import heapq
from itertools import count
import math
import re
import unicodedata

from edge_contracts.gnss_enu import SE2Transform
from edge_contracts.occupancy import Grid, finite


def semantic_evaluation_stamp(layers, snapshot):
    """Compare a campus map's signed sampling basis to this Rover observation."""
    if "clock_basis" not in layers:
        stamp = snapshot.get("stamp")
        return stamp if type(stamp) is int else None
    tracking = snapshot.get("base_tracking") or {}
    fields = ("odom_boot_id", "odom_epoch", "status_gid")
    basis = {"domain": snapshot.get("clock_domain"), **{k: tracking.get(k) for k in fields}}
    now, issued = snapshot.get("ros_now_ns"), layers.get("stamp_ns")
    if (basis["domain"] != "ros_sim_time" or not all(basis.values()) or layers["clock_basis"] != basis
            or type(now) is not int or type(issued) is not int or not 0 < issued <= now):
        raise ValueError("semantic_clock_unverified")
    return now

SURFACE_STEPPABLE = {
    "paved": 1.00,
    "indoor": 1.00,
    "survey_footpath": 0.96,
    "gravel": 0.74,
    "curb_step": 0.48,
    "steep_rough": 0.30,
}

TOUR_SPLIT_RE = re.compile(
    r"(?:\s*(?:->|→|=>)\s*)"
    r"|(?:[、；;]\s*)"
    r"|(?:[，,]\s*(?:再(?:依次)?|然后(?:再)?|接着(?:再)?|随后|最后(?:再)?|并(?:前往|去|到|返回|回到)))"
    r"|(?:\s*(?:再去|再到|再前往|再回到|再回|然后去|然后前往|然后回到|接着去|接着前往|最后返回|最后回到|最后去)\s*)"
)
STOP_VERB_PREFIX_RE = re.compile(
    r"^(?:(?:请|麻烦|帮我|请你|我想让你|让你|带我|我要|我想)\s*)*(?:先|最后|然后|接着|随后|再)?\s*(?:把车)?(?:依次)?(?:前往|导航到|开到|开去|走到|移动到|驶向|驶到|巡航|巡访|巡查一下|巡检一下|巡查|巡视|巡检|靠近查看|靠近|返回|回到|去往|去看看|过去看看|去|到)\s*"
)
STOP_COLLOQUIAL_SUFFIX_RE = re.compile(
    r"\s*(?:看看|看一眼|转转|逛逛|停靠一下|停一下|打卡|待会儿|巡查一下|巡检一下|检查一下|查看一下|看一下|待命|吧)$"
)
GNSS_PAREN_RE = re.compile(
    r"^(?:经纬度|gps|wgs84)\s*[:：]?\s*[\(\[（]?\s*([+-]?\d+(?:\.\d+)?)\s*[,，\s]\s*([+-]?\d+(?:\.\d+)?)\s*[\)\]）]?$",
    re.I,
)
GNSS_CN_RE = re.compile(
    r"^(北纬|南纬)\s*(\d+(?:\.\d+)?)\s*°?\s*[,，\s]*\s*(东经|西经)\s*(\d+(?:\.\d+)?)\s*°?$"
)
LOCAL_XY_RE = re.compile(
    r"^(?:(?:局部坐标|相对坐标|里程计坐标|坐标|odom)\s*[:：]?\s*[\(\[（]?\s*([+-]?\d+(?:\.\d+)?)\s*[,，\s]\s*([+-]?\d+(?:\.\d+)?)\s*[\)\]）]?"
    r"|[\(\[（]\s*([+-]?\d+(?:\.\d+)?)\s*[,，]\s*([+-]?\d+(?:\.\d+)?)\s*[\)\]）])\s*m?$",
    re.I,
)


def _parse_local_xy_query(query):
    text = unicodedata.normalize("NFKC", query).strip()
    m = LOCAL_XY_RE.match(text)
    if not m:
        return None
    gx = m.group(1) if m.group(1) is not None else m.group(3)
    gy = m.group(2) if m.group(2) is not None else m.group(4)
    x_val, y_val = float(gx), float(gy)
    if math.isfinite(x_val) and math.isfinite(y_val):
        return x_val, y_val
    return None


def _parse_gnss_query(query):
    text = unicodedata.normalize("NFKC", query).strip()
    m = GNSS_PAREN_RE.match(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return lat, lon
    m2 = GNSS_CN_RE.match(text)
    if m2:
        lat = float(m2.group(2)) * (-1.0 if m2.group(1) == "南纬" else 1.0)
        lon = float(m2.group(4)) * (-1.0 if m2.group(3) == "西经" else 1.0)
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return lat, lon
    return None


def _tracking_scope(snap):
    basis = snap.get("base_tracking") or {}
    keys = ("tracking_frame", "robot_base_frame", "odom_epoch", "odom_boot_id", "tracking_source_gid", "status_gid")
    if (not isinstance(basis, dict) or not all(isinstance(basis.get(k), str) and basis[k] for k in keys)
            or basis["tracking_frame"] != snap["pose"].get("frame") or basis["tracking_frame"] != snap["grid"].get("frame")
            or basis["robot_base_frame"] != snap["pose"].get("child_frame")
            or type(basis.get("stamp_ns")) is not int or basis["stamp_ns"] != snap.get("pose_stamp_ns")):
        return None
    return {k: basis[k] for k in keys}


def _geodetic_transform(snap, tracking, expected_origin, world):
    loc = snap.get("localization") or {}
    if not isinstance(loc, dict):
        return None
    origin, stamp, transform = loc.get("enu_origin"), loc.get("tracking_stamp_ns"), loc.get("t_map_odom")
    now = snap.get("ros_now_ns", snap.get("pose_stamp_ns"))
    if (tracking and loc.get("aligned") is True and loc.get("global_frame") == world and
            isinstance(loc.get("localization_source_gid"), str) and loc["localization_source_gid"] and
            all(loc.get(k) == v for k, v in tracking.items() if k != "status_gid") and
            type(stamp) is int and type(now) is int and stamp > 0 and 0 <= now - stamp <= 500_000_000 and
            abs(stamp - snap["pose_stamp_ns"]) <= 500_000_000 and
            isinstance(origin, list) and len(origin) == 3 and all(map(finite, origin)) and
            isinstance(expected_origin, list) and len(expected_origin) == 3 and all(map(finite, expected_origin)) and
            all(abs(x - y) <= eps for x, y, eps in zip(origin, expected_origin, (1e-8, 1e-8, .005))) and
            isinstance(transform, list) and len(transform) == 3 and all(map(finite, transform))):
        return SE2Transform.from_list(transform)
    return None


def _alignment(snap, row=None):
    if not snap or not row or not row.get("alignment_target"):
        return None
    tracking = _tracking_scope(snap)
    previous = row.get("relocalization_receipt") or {}
    if not tracking or previous and previous.get("tracking") != tracking:
        return None
    target = row["alignment_target"]
    loc = snap.get("localization") or {}
    if not isinstance(loc, dict):
        return None
    ref = loc.get("alignment_map_ref")
    pinned = row.get("live_alignment_source_gid") or previous.get("localization_source_gid")
    local_identity = row.get("local_reloc_identity") == {"tracking": tracking, "target": target}
    # A scan lock seeds planning. A verified live transform may supersede it, but
    # an expired/mismatched live registration must never revive the frozen lock.
    if pinned or loc.get("aligned") is True:
        if not (isinstance(ref, dict) and all(ref.get(k) == target["ref"].get(k) for k in ("id", "revision", "frame"))):
            return None
        if previous and not pinned and not local_identity:
            return None
        expected_gid = pinned or row.get("local_reloc_source_gid")
        geo = _geodetic_transform(snap, tracking, target.get("enu_origin"), target["ref"]["frame"])
        if geo and (not expected_gid or expected_gid == loc.get("localization_source_gid")):
            return geo, loc
        return None
    local = row.get("local_t_map_odom_override")
    if isinstance(local, list) and len(local) == 3 and all(map(finite, local)) and local_identity:
        return SE2Transform.from_list(local), dict(
            pos_std_m=row.get("local_pos_std_m"),
            yaw_std_deg=row.get("local_yaw_std_deg"),
            reloc_method=row["local_reloc_method"],
        )
    return None


def project_arrival(odom_xy, t_map_odom, goal_xy, radius_m):
    """Recompute geometry only. Callers separately verify source, time and authorization."""
    for values, width in ((odom_xy, 2), (goal_xy, 2), (t_map_odom, 3)):
        if not isinstance(values, (tuple, list)) or len(values) != width or not all(map(finite, values)):
            raise ValueError("arrival_geometry_invalid")
    if not finite(radius_m) or radius_m <= 0:
        raise ValueError("arrival_radius_invalid")
    projected = SE2Transform.from_list(t_map_odom).apply_point(odom_xy)
    distance = math.dist(projected, goal_xy)
    if not math.isfinite(distance):
        raise ValueError("arrival_geometry_invalid")
    return dict(observed_map_xy=projected, residual_m=distance, inside=distance <= radius_m)


def _active_t_map_odom(snap, row=None):
    alignment = _alignment(snap, row)
    return alignment[0] if alignment else SE2Transform()


def _is_global_aligned(snap, row=None):
    return _alignment(snap, row) is not None


def _frames_compatible(map_frame, snap, row=None):
    p_frame = snap["pose"].get("frame")
    g_frame = snap["grid"].get("frame")
    return bool(p_frame and p_frame == g_frame and (
        p_frame == map_frame or
        row and map_frame == (row.get("alignment_target") or {}).get("ref", {}).get("frame")
        and _is_global_aligned(snap, row)
    ))


def _odom_exec_area(map_area, t_mo: SE2Transform, *, pad: float = 25.0) -> list[float]:
    x0, y0, x1, y1 = (float(v) for v in map_area[:4])
    if t_mo.is_identity():
        return [x0 - pad, y0 - pad, x1 + pad, y1 + pad]
    t_om = t_mo.inverse()
    corners = [t_om.apply_point(pt) for pt in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
    ox0 = min(c[0] for c in corners) - pad
    oy0 = min(c[1] for c in corners) - pad
    ox1 = max(c[0] for c in corners) + pad
    oy1 = max(c[1] for c in corners) + pad
    return [round(ox0, 2), round(oy0, 2), round(ox1, 2), round(oy1, 2)]


def normalize(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def xy(pose):
    return [pose["x"], pose["y"]]


def finite_stop(stop):
    values = [stop.get(k) for k in ("last_linear_mps", "last_angular_rad_s", "quiet_acquisition_ms", "quiet_arrival_ms")]
    return (all(type(v) in (int, float) and math.isfinite(v) for v in values)
            and abs(values[0]) <= .02 and abs(values[1]) <= .04 and min(values[2:]) >= 240)


def _bound_query(binding):
    return f"{binding['label']} [#{binding['entity_id']}]"


def _map_selection_message(code):
    if code == "map_revision_changed":
        return "已发布地图修订已改变，请在当前地图重新点选目标"
    return "已确认实体与点选记录不一致，请在当前地图重新点选目标"


def _selected_marker(binding, publication):
    ref = publication.get("map_ref") or {}
    if (ref.get("id"), ref.get("revision")) != (binding["map_id"], binding["map_revision"]):
        return False
    matches = [m for m in publication.get("semantic", []) if m.get("entity_id") == binding["entity_id"]]
    return (len(matches) == 1 and matches[0].get("state") == "confirmed"
            and matches[0].get("name") == binding["label"] and bool(matches[0].get("entrance_pose")))


def _preview_start(snap, ref, metadata):
    if not isinstance(snap, dict):
        return None, "pose_unavailable"
    pose = snap.get("pose") or {}
    stamp, now = snap.get("pose_header_ns", snap.get("pose_stamp_ns")), snap.get("ros_now_ns")
    if (type(stamp) is not int or type(now) is not int or stamp <= 0 or
            not -250_000_000 <= now - stamp <= 1_200_000_000 or
            not all(finite(pose.get(k)) for k in ("x", "y", "yaw")) or
            not isinstance(snap.get("grid"), dict)):
        return None, "pose_unavailable"
    ctx = {"alignment_target": {"ref": ref, "enu_origin": metadata.get("enu_origin")}}
    if not _frames_compatible(ref["frame"], snap, ctx):
        return None, "frame_mismatch"
    if pose["frame"] == ref["frame"]:
        return xy(pose), None
    return list(_active_t_map_odom(snap, ctx).apply_point(xy(pose))), None


def _append_bounded_trail(trail, position, *, max_points=2400):
    if not trail:
        trail.append(position)
        return 0.0
    step_dist = math.dist(trail[-1], position)
    if step_dist < 0.025:
        return 0.0
    trail.append(position)
    if len(trail) > max_points:
        compacted = [trail[0], *trail[1:-1:2], trail[-1]]
        trail[:] = compacted
    return step_dist


def _parse_tour_queries(raw_target):
    text = unicodedata.normalize("NFKC", raw_target).strip().rstrip("。.!！")
    protected = re.sub(
        r"((?:经纬度|gps|wgs84|局部坐标|相对坐标|里程计坐标|坐标|odom)\s*[:：]?\s*[\(\[（]?\s*[+-]?\d+(?:\.\d+)?)\s*[,，]\s*([+-]?\d+(?:\.\d+)?\s*[\)\]）]?)",
        r"\1|\2",
        text,
        flags=re.I,
    )
    protected = re.sub(
        r"([\(\[（]\s*[+-]?\d+(?:\.\d+)?)\s*[,，]\s*([+-]?\d+(?:\.\d+)?\s*[\)\]）])",
        r"\1|\2",
        protected,
    )
    protected = re.sub(
        r"((?:北纬|南纬)\s*\d+(?:\.\d+)?\s*°?)\s*[,，]\s*((?:东经|西经)\s*\d+(?:\.\d+)?\s*°?)",
        r"\1|\2",
        protected,
    )
    parts = [p.strip() for p in TOUR_SPLIT_RE.split(protected) if p and p.strip()]
    if len(parts) <= 1 and ("，" in protected or "," in protected):
        comma_parts = [p.strip() for p in re.split(r"[，,]", protected) if p and p.strip()]
        if len(comma_parts) > 1:
            parts = comma_parts
    cleaned = []
    for idx, item in enumerate(parts):
        item = item.replace("|", ", ")
        tok = STOP_VERB_PREFIX_RE.sub("", item).strip() if idx > 0 else STOP_VERB_PREFIX_RE.sub("", item).strip() or item.strip()
        tok = STOP_COLLOQUIAL_SUFFIX_RE.sub("", tok).strip() or tok
        if tok:
            cleaned.append(tok)
    if not 1 <= len(cleaned) <= 24:
        raise ValueError("tour_stop_budget_exceeded")
    return cleaned


def _polyline_length(points):
    if not isinstance(points, list) or len(points) < 2:
        return 0.0
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def _corridor_box_points(points, area_bounds, pad=4.2):
    ax0, ay0, ax1, ay1 = area_bounds
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [
        round(max(ax0, min(xs) - pad), 2),
        round(max(ay0, min(ys) - pad), 2),
        round(min(ax1, max(xs) + pad), 2),
        round(min(ay1, max(ys) + pad), 2),
    ]


def _corridor_box(a, b, area_bounds, pad=4.2):
    return _corridor_box_points((a, b), area_bounds, pad=pad)


def _merge_corridor_relay_legs(
    start_xy,
    segs,
    *,
    area_bounds,
    stop_index,
    tile_resolution_m=0.40,
    max_step_m=1.40,
    pad_m=4.2,
    max_box_cells=28000,
    max_chunk_length_m=85.0,
):
    if not segs:
        return []
    res = max(0.10, float(tile_resolution_m or 0.40))
    len_cap = min(float(max_chunk_length_m), max(24.0, 160.0 * float(max_step_m)))
    legs = []
    chunk_start = [float(start_xy[0]), float(start_xy[1])]
    chunk = []
    chunk_len = 0.0
    for wp, surf in segs:
        prev_pt = chunk[-1][0] if chunk else chunk_start
        step_d = math.dist(prev_pt, wp)
        cand_pts = [chunk_start, *(p for p, _ in chunk), wp]
        cbox = _corridor_box_points(cand_pts, area_bounds, pad=pad_m)
        est_cells = max(8, math.ceil((cbox[2] - cbox[0]) / res)) * max(8, math.ceil((cbox[3] - cbox[1]) / res))
        if chunk and (chunk_len + step_d > len_cap or est_cells > max_box_cells):
            legs.append({
                "goal": chunk[-1][0],
                "map_goal": chunk[-1][0],
                "surface": chunk[-1][1],
                "stop_index": None,
                "corridor_waypoints": list(chunk),
            })
            chunk_start = list(chunk[-1][0])
            chunk = [(wp, surf)]
            chunk_len = math.dist(chunk_start, wp)
        else:
            chunk.append((wp, surf))
            chunk_len += step_d
    if chunk:
        legs.append({
            "goal": chunk[-1][0],
            "map_goal": chunk[-1][0],
            "surface": chunk[-1][1],
            "stop_index": stop_index,
            "corridor_waypoints": list(chunk),
        })
    return legs


def _topological_walk_route(walk_graph, start_xy, goal_xy, *, min_steppable=0.0):
    nodes = {k: [float(v[0]), float(v[1])] for k, v in (walk_graph.get("nodes") or {}).items()}
    raw_edges = walk_graph.get("edges") or []
    if not nodes or not raw_edges:
        return [([float(goal_xy[0]), float(goal_xy[1])], "paved")], math.dist(start_xy, goal_xy), set()
    adj = {nid: [] for nid in nodes}
    rejected_surfaces = set()
    admissible_edges = []
    for e in raw_edges:
        u, v = e["from"], e["to"]
        if u not in nodes or v not in nodes:
            continue
        surf = e.get("surface", "paved")
        step_val = float(e.get("steppable", SURFACE_STEPPABLE.get(surf, 1.0)))
        if step_val < min_steppable:
            rejected_surfaces.add(surf)
            continue
        dist = math.dist(nodes[u], nodes[v])
        adj[u].append((v, dist, surf))
        adj[v].append((u, dist, surf))
        admissible_edges.append((u, v, surf))

    def _attach_virtual(vid, pt):
        adj[vid] = []
        nodes[vid] = [float(pt[0]), float(pt[1])]
        best = []
        for u, v, surf in admissible_edges:
            ax, ay = nodes[u]
            bx, by = nodes[v]
            dx, dy = bx - ax, by - ay
            denom = dx * dx + dy * dy
            t = min(1.0, max(0.0, ((pt[0] - ax) * dx + (pt[1] - ay) * dy) / denom)) if denom > 1e-12 else 0.0
            proj = [ax + t * dx, ay + t * dy]
            d_perp = math.dist(pt, proj)
            best.append((d_perp, u, v, surf, proj))
        best.sort(key=lambda item: item[0])
        if not best:
            return
        min_perp = best[0][0]
        if min_perp > 4.5:
            return
        for d_perp, u, v, surf, _ in best[:3]:
            if d_perp <= min(4.5, min_perp + 0.8):
                for target in (u, v):
                    d_node = math.dist(pt, nodes[target])
                    adj[vid].append((target, d_node, surf))
                    adj[target].append((vid, d_node, surf))

    if math.dist(start_xy, goal_xy) <= 6.0:
        for u, v, surf in admissible_edges:
            ax, ay = nodes[u]
            bx, by = nodes[v]
            dx, dy = bx - ax, by - ay
            denom = dx * dx + dy * dy
            if denom <= 1e-12:
                continue
            ts = min(1.0, max(0.0, ((start_xy[0] - ax) * dx + (start_xy[1] - ay) * dy) / denom))
            tg = min(1.0, max(0.0, ((goal_xy[0] - ax) * dx + (goal_xy[1] - ay) * dy) / denom))
            if (math.dist(start_xy, [ax + ts * dx, ay + ts * dy]) <= 2.2
                    and math.dist(goal_xy, [ax + tg * dx, ay + tg * dy]) <= 2.2):
                return [([float(goal_xy[0]), float(goal_xy[1])], surf)], math.dist(start_xy, goal_xy), rejected_surfaces

    _attach_virtual("__start__", start_xy)
    _attach_virtual("__goal__", goal_xy)
    serial = count()
    pq = [(0.0, next(serial), "__start__")]
    costs = {"__start__": 0.0}
    prev = {}
    while pq:
        cost, _, curr = heapq.heappop(pq)
        if cost > costs.get(curr, math.inf):
            continue
        if curr == "__goal__":
            chain = []
            node = curr
            while node != "__start__":
                pnode, surf = prev[node]
                chain.append((nodes[node], surf))
                node = pnode
            chain.reverse()
            compact_chain = []
            for pt, surf in chain:
                if compact_chain and math.dist(compact_chain[-1][0], pt) < 0.30:
                    compact_chain[-1] = (pt, surf)
                else:
                    compact_chain.append((pt, surf))
            subdivided = []
            cursor = [float(start_xy[0]), float(start_xy[1])]
            for target_pt, surf in compact_chain:
                seg_len = math.dist(cursor, target_pt)
                if seg_len < 0.30 and target_pt != nodes["__goal__"]:
                    continue
                splits = max(1, math.ceil(seg_len / 17.0))
                for k in range(1, splits + 1):
                    alpha = k / splits
                    wp = [
                        round(cursor[0] + (target_pt[0] - cursor[0]) * alpha, 3),
                        round(cursor[1] + (target_pt[1] - cursor[1]) * alpha, 3),
                    ]
                    if k == splits and target_pt == nodes["__goal__"]:
                        wp = [float(goal_xy[0]), float(goal_xy[1])]
                    subdivided.append((wp, surf))
                cursor = target_pt
            if not subdivided:
                subdivided.append(([float(goal_xy[0]), float(goal_xy[1])], "paved"))
            total_len = _polyline_length([start_xy, *(pt for pt, _ in subdivided)])
            return subdivided, total_len, rejected_surfaces
        for nxt, w, surf in adj.get(curr, ()):
            ncost = cost + w
            if ncost < costs.get(nxt, math.inf):
                costs[nxt] = ncost
                prev[nxt] = (curr, surf)
                heapq.heappush(pq, (ncost, next(serial), nxt))
    return None, 0.0, rejected_surfaces


def unknown_point(raw, bounds, pose, avoid):
    grid = Grid(raw)
    x0, y0, x1, y1 = bounds
    options = []
    for i, cell in enumerate(grid.cells):
        if cell != -1:
            continue
        point = grid.center(i)
        if (x0 <= point[0] <= x1 and y0 <= point[1] <= y1
                and all(math.dist(point, item["center"]) > item["radius"] for item in avoid)):
            options.append((math.dist(point, pose), point))
    return min(options, default=(0, None))[1]


def _normalize_yaw(angle):
    if type(angle) not in (int, float) or not math.isfinite(angle):
        return None
    wrapped = (float(angle) + math.pi) % (2.0 * math.pi) - math.pi
    return round(wrapped, 6)
