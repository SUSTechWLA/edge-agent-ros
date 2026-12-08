"""Durable task-level exploration and long-horizon campus relay. Planning providers have no motion authority."""
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import heapq
from itertools import count
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from threading import BoundedSemaphore, Event, RLock, Thread
import time
import unicodedata
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from edge_contracts.gnss_enu import SE2Transform, lla_to_enu, snap_enu_to_walk_graph, wrap_angle
from edge_contracts.gnss_relocalization import (
    StructuralScanMatcher,
    plan_relocalization_bootstrap_vector,
    scan_ranges_to_base_points,
)
from edge_contracts.occupancy import (
    Grid,
    clearance_mask,
    finite,
    grid_cells_view,
    materialize_grid_cells_list,
    pack_payload_grids_wire,
    sanitize_checkpoint_rows,
)
from edge_contracts.semantic_costmap import (
    LOCOMOTION_PROFILES,
    conditional_preference_cost,
    monotonic_cell_admitted,
    validate_semantic_layers,
)
from edge_contracts.semantic_scene import attach_sign_entities, compact_scene
from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
from exploration.checkpoint import SessionWalStore, checkpoint
from navigation.grid_corridor import route_admission, segment_admitted
from navigation.topological_patrol import is_topological_patrol_query
from exploration import survey_floor
from exploration.scan_store import ScanStore


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
TERMINAL = {"SUCCEEDED", "BLOCKED", "RECOVERY_REQUIRED"}
CORE_TERMINAL = {"SUCCEEDED", "FAILED", "CANCELED", "RECOVERY_REQUIRED"}
FRONTIER = "exploration.frontier"
SEMANTIC = "map.semantic_observe"
RESOLVE = "map.semantic_resolve"
PUBLISH = "map.publish"
LOAD = "map.load"
ROUTE = "planning.survey_route"
CORRIDOR = "planning.corridor_review"
TOPOLOGY_PATROL = "planning.topological_patrol"
RECOVERABLE_CODES = {"navigation.no_safe_path", "navigation.path_blocked", "navigation.ttc_insufficient"}
NATIVE_REVIEW_CODES = {"navigation.dynamic_yield", "navigation.dynamic_observing", "navigation.dynamic_unobserved",
                       "navigation.dynamic_recheck", "navigation.dynamic_clear"}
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
    keys = ("tracking_frame","robot_base_frame","odom_epoch","odom_boot_id","tracking_source_gid","status_gid")
    if (not all(isinstance(basis.get(k),str) and basis[k] for k in keys)
            or basis["tracking_frame"] != snap["pose"].get("frame") or basis["tracking_frame"] != snap["grid"].get("frame")
            or basis["robot_base_frame"] != snap["pose"].get("child_frame")
            or type(basis.get("stamp_ns")) is not int or basis["stamp_ns"]!=snap.get("pose_stamp_ns")):
        return None
    return {k:basis[k] for k in keys}


def _alignment(snap, row=None):
    if not snap or not row or not row.get("alignment_target"):
        return None
    tracking = _tracking_scope(snap)
    previous = row.get("relocalization_receipt") or {}
    if not tracking or previous and previous.get("tracking") != tracking:
        return None
    target = row["alignment_target"]
    loc = snap.get("localization") or {}
    ref = loc.get("alignment_map_ref")
    if isinstance(ref,dict) and all(ref.get(k)==target["ref"].get(k) for k in ("id","revision","frame")):
        geo = _geodetic_transform(snap,tracking,target.get("enu_origin"),target["ref"]["frame"])
        if geo and (not previous or previous.get("localization_source_gid")==loc.get("localization_source_gid")):
            return geo,loc
    local = row.get("local_t_map_odom_override")
    if (isinstance(local,list) and len(local)==3 and all(map(finite,local))
            and row.get("local_reloc_identity")=={"tracking":tracking,"target":target}):
        return SE2Transform.from_list(local), dict(pos_std_m=row.get("local_pos_std_m"),
                                                  yaw_std_deg=row.get("local_yaw_std_deg"),reloc_method=row["local_reloc_method"])
    return None


def _geodetic_transform(snap, tracking, expected_origin, world):
    loc = snap.get("localization") or {}
    origin, stamp, transform = loc.get("enu_origin"),loc.get("tracking_stamp_ns"),loc.get("t_map_odom")
    if (tracking and loc.get("aligned") is True and loc.get("global_frame")==world and
            isinstance(loc.get("localization_source_gid"),str) and loc["localization_source_gid"] and
            all(loc.get(k)==v for k,v in tracking.items() if k!="status_gid") and
            type(stamp) is int and abs(stamp-snap["pose_stamp_ns"])<=500_000_000 and
            isinstance(origin,list) and len(origin)==3 and all(map(finite,origin)) and
            isinstance(expected_origin,list) and len(expected_origin)==3 and all(map(finite,expected_origin)) and
            all(abs(x-y)<=eps for x,y,eps in zip(origin,expected_origin,(1e-8,1e-8,.005))) and
            isinstance(transform,list) and len(transform)==3 and all(map(finite,transform))):
        return SE2Transform.from_list(transform)
    return None


def _active_t_map_odom(snap, row=None):
    alignment = _alignment(snap,row)
    return alignment[0] if alignment else SE2Transform()


def _is_global_aligned(snap, row=None):
    return _alignment(snap,row) is not None


def _frames_compatible(map_frame, snap, row=None):
    p_frame = snap["pose"].get("frame")
    g_frame = snap["grid"].get("frame")
    return bool(p_frame and p_frame==g_frame and (p_frame==map_frame or
                row and map_frame==(row.get("alignment_target") or {}).get("ref",{}).get("frame")
                and _is_global_aligned(snap,row)))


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


_INPROCESS_ENDPOINTS: dict = {}


def _snapshot_directory_pins(directory) -> dict[str, tuple[str, str, str]]:
    by_url: dict[str, tuple[str, str, str]] = {}
    if not directory:
        return by_url
    try:
        snap = ServiceSnapshot(Path(directory))
    except Exception:
        return by_url
    for svc_name in snap.owners:
        try:
            pin = snap.pin(svc_name)
        except Exception:
            continue
        ep = pin.get("endpoint")
        if isinstance(ep, str) and ep:
            by_url[ep] = (str(pin["plugin_id"]), str(pin["plugin_version"]), str(pin["binding"]))
    return by_url


def register_inprocess_endpoints(base_url, endpoints, *, plugin_id=None, plugin_version=None, binding=None, directory=None):
    """Register co-located provider callables bound to descriptor identity so version handoffs never call stale code."""
    prefix = str(base_url).rstrip("/")
    dir_pins = _snapshot_directory_pins(directory)
    explicit_identity = (
        (str(plugin_id), str(plugin_version), str(binding or ""))
        if plugin_id is not None and plugin_version is not None
        else None
    )
    for path, handler in dict(endpoints).items():
        full_url = f"{prefix}/{str(path).lstrip('/')}"
        _INPROCESS_ENDPOINTS[full_url] = {
            "handler": handler,
            "bound_identity": explicit_identity or dir_pins.get(full_url),
            "slots": BoundedSemaphore(1),
        }


def clear_inprocess_endpoints():
    """Clear co-located in-process provider endpoint table."""
    _INPROCESS_ENDPOINTS.clear()


def _invoke_inprocess_bounded(entry, call_body: dict, timeout: float | None):
    handler = entry["handler"]
    if timeout is None or not (isinstance(timeout, (int, float)) and math.isfinite(timeout) and timeout > 0):
        raise ValueError("inprocess_provider_invalid_timeout")
    deadline = time.monotonic() + timeout
    slots = entry["slots"]
    if not slots.acquire(timeout=min(float(timeout), 0.5)):
        raise TimeoutError("inprocess_provider_pool_saturated")
    outcome: dict = {}
    done = Event()

    def _run():
        try:
            outcome["value"] = handler(call_body)
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc
        finally:
            done.set()
            slots.release()

    worker = Thread(target=_run, name="edge-inproc-call", daemon=True)
    worker.start()
    if not done.wait(timeout=max(0.0, deadline - time.monotonic())):
        raise TimeoutError(f"inprocess_provider_timeout ({timeout}s)")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def _resolve_inprocess_handler(url: str, *, expected_pin: dict | None = None):
    if os.getenv("EDGE_DISABLE_INPROCESS_PROVIDERS") == "1":
        return None
    entry = _INPROCESS_ENDPOINTS.get(url)
    if not isinstance(entry, dict) or not callable(entry.get("handler")):
        return None
    if expected_pin is not None:
        current_id = (
            str(expected_pin.get("plugin_id") or ""),
            str(expected_pin.get("plugin_version") or ""),
            str(expected_pin.get("binding") or ""),
        )
        bound = entry.get("bound_identity")
        if not all(current_id) or bound != current_id:
            return None
    return entry


def request(url, body=None, timeout=4.5, *, allow_inprocess=True, expected_pin=None):
    handler = _resolve_inprocess_handler(url, expected_pin=expected_pin) if (allow_inprocess and body is not None) else None
    if handler is not None:
        call_body = dict(body)
        if url.endswith("/load"):
            call_body.setdefault("_inprocess", True)
        value = _invoke_inprocess_bounded(handler, call_body, timeout)
        if not isinstance(value, dict):
            raise ValueError("provider_response_invalid")
        return value
    data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
    req = Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    with urlopen(req, timeout=timeout) as response:
        raw = response.read(8*1024*1024+1)
    if len(raw) > 8*1024*1024:
        raise ValueError("provider_response_too_large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("provider_response_invalid")
    return value


def normalize(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def xy(pose):
    return [pose["x"], pose["y"]]


def finite_stop(stop):
    values = [stop.get(k) for k in ("last_linear_mps","last_angular_rad_s","quiet_acquisition_ms","quiet_arrival_ms")]
    return (all(type(v) in (int,float) and math.isfinite(v) for v in values)
            and abs(values[0])<=.02 and abs(values[1])<=.04 and min(values[2:])>=240)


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
    # Protect commas inside GPS / 经纬度 / 局部坐标 / (x, y) pairs before splitting stops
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


def _corridor_box(a, b, area_bounds, pad=4.2):
    return _corridor_box_points((a, b), area_bounds, pad=pad)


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
    """Merge consecutive walk_graph segments for a single stop into whole-corridor continuous legs.

    Eliminates unnecessary mid-route stop-and-reaim pivots at intermediate walk_graph vertices
    while keeping each corridor subgrid within native tile resolution (<= max_box_cells) and
    well below the 256-waypoint continuous path contract limit.
    """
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
        # Check if start and goal lie on the same admissible corridor segment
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


def _synthesize_semantic_base(row, grid, config):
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


def _build_mission_scene(row, grid, source_ref, stamp_ns):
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


class SurveyWriterBusy(Exception):
    """The requested projection could not acquire the survey lock within its read budget."""


class Survey:
    def __init__(self, rover, config, state, directory, agent, *, cloud_escalator=None):
        self.rover, self.config, self.path, self.directory, self.agent = rover, config, Path(state), directory, agent
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self._wal_store = (
            SessionWalStore(self.path, flush_interval_s=float(os.environ.get("EDGE_SESSION_JSON_FLUSH_S", "15.0")))
            if os.environ.get("EDGE_SESSION_WAL_MODE") == "1"
            else None
        )
        if self._wal_store is not None:
            self.rows = self._wal_store.load()
        else:
            self.rows = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        self._remember_committed_status(self.rows, committed_at=None)
        self.next_tick = self.missing_since = 0.0
        self._semantic_cache = {}
        self._floor_accumulator = None
        self._floor_live = None
        self.scans = ScanStore(self.path.parent / "scan_sessions.sqlite3")
        self._scan_live = None
        self._next_scan_publish = 0.
        self._scan_storage_fault = None
        self.unavailable_entity_ids = set()
        self._preview_receipts: OrderedDict = OrderedDict()
        self.cloud_escalator = cloud_escalator
        if self.cloud_escalator is None and isinstance(config.get("cloud_escalation"), dict) and config["cloud_escalation"].get("enabled"):
            from agent.cloud_escalation import CloudEscalationCoordinator
            esc_cfg = config["cloud_escalation"]
            self.cloud_escalator = CloudEscalationCoordinator(
                model_url=esc_cfg.get("url") or os.environ.get("EDGE_CLOUD_ESCALATION_URL", ""),
                cloud_model=esc_cfg.get("model") or os.environ.get("EDGE_CLOUD_ESCALATION_MODEL", "claude-sonnet-4-5"),
                max_escalations_per_task=int(esc_cfg.get("max_escalations_per_task", 2)),
            )

    def _try_cloud_mapless_escalation(self, row, query: str, snap: dict):
        if self.cloud_escalator is None:
            return None
        from edge_contracts.frontier_brain import IncidentSnapshot
        pose = snap.get("pose") or {}
        px, py = xy(pose)
        pyaw = float(pose.get("yaw", 0.0)) if isinstance(pose, dict) else 0.0
        loc_prof = str(self.config.get("locomotion_profile") or "lingao_wheeled")
        incident = IncidentSnapshot(
            task_id=str(row.get("id") or "survey-task"),
            operation_id=f"{row.get('id', 'survey')}/mapless_escalate",
            fault_code="mapless_semantic_unknown",
            goal_text=query,
            pose_xy_yaw=(px, py, pyaw),
            locomotion_profile=loc_prof,
            allow_steppable=(loc_prof != "lingao_wheeled"),
            slam_state=str((snap.get("global_alignment") or {}).get("state") or "INDOOR_ODOM_HOLD"),
            min_clearance_m=float(snap.get("min_clearance_m", 1.0)),
            known_places=(),
            extra_context={"mode": "live-rolling-window", "area_bounds": self.config.get("area", {}).get("bounds")},
        )
        outcome = self.cloud_escalator.escalate(incident)
        row["cloud_escalation"] = outcome.to_dict()
        if outcome.status == "REPAIRED" and outcome.proposal and outcome.proposal.kind == "REPLAN_SUBGOALS" and outcome.proposal.detour_waypoints_xy:
            wx, wy = outcome.proposal.detour_waypoints_xy[0]
            goal = [round(float(wx), 3), round(float(wy), 3)]
            return goal, f"云端规划({goal[0]:.2f},{goal[1]:.2f})", f"云端智脑自修复 ({outcome.cloud_model})"
        return None

    def save(self, *, force_json: bool = False):
        sanitized = sanitize_checkpoint_rows(self.rows)
        if self._wal_store is not None:
            self._wal_store.save(sanitized, force_json=force_json)
        else:
            checkpoint(self.path, sanitized)
        self._remember_committed_status(sanitized, committed_at=time.time())

    def _remember_committed_status(self, rows, *, committed_at):
        # Only scalar facts or explicitly copied small fields cross the writer/reader boundary.
        facts = {}
        for key, row in rows.items():
            fact = {name: row[name] for name in ("id", "task_id", "operation_id", "kind", "text",
                    "status", "phase", "reason", "updated") if name in row}
            if row.get("kind") == "map_import":
                fact["map_ref"] = dict(row.get("map_ref") or {})
            if isinstance(row.get("destination"), dict):
                fact["destination"] = {"state": row["destination"].get("state")}
            if isinstance(row.get("diagnosis_override"), dict):
                fact["diagnosis_override"] = {k: row["diagnosis_override"][k] for k in
                    ("boundary_kind", "title", "severity", "summary") if k in row["diagnosis_override"]}
            facts[key] = fact
        self._committed_status = (facts, committed_at, time.time())

    @contextmanager
    def _projection_lock(self, timeout):
        if not self.lock.acquire(timeout=timeout):
            raise SurveyWriterBusy
        try:
            yield
        finally:
            self.lock.release()

    def read_status(self, key=None, *, floor_view=False, published_view=False):
        try:
            return 200, self.show(key, floor_view=floor_view, published_view=published_view, lock_timeout=0.03)
        except SurveyWriterBusy:
            if floor_view or published_view:
                return 503, {"code": "survey.writer_busy", "error": "地图读取暂忙", "retryable": True}
            rows, committed_at, captured_at = self._committed_status
            projection = {"kind": "last_committed", "code": "survey.writer_busy", "stale": True,
                          "committed_at_s": committed_at, "captured_at_s": captured_at}
            selected = self._select_status_row(rows, key)
            mission = {**deepcopy(selected), "projection": projection} if selected else None
            if mission:
                diagnosis = self._build_diagnosis(mission)
                mission.pop("diagnosis_override", None)
                if diagnosis:
                    mission["diagnosis"] = {k: diagnosis[k] for k in
                        ("boundary_kind", "title", "severity", "summary") if k in diagnosis}
            tasks = [{k: row[k] for k in ("id", "text", "status") if k in row}
                     for row in reversed(rows.values())]
            aliases = self.config.get("area", {}).get("aliases", [])
            return 200, dict(environment=self.config.get("environment", "simulation"), area=next(iter(aliases), None),
                             mission=mission, tasks=tasks, projection=projection)

    def scan_command(self, body):
        with self.lock:
            return self.scans.command(body)

    def scan_tool(self, body):
        op, args = body["operation_id"],body["arguments"]
        task_id, sep, number = op.rpartition("/step/")
        if (not sep or not number.isdecimal() or not 1 <= int(number) <= 16 or not ID.fullmatch(task_id) or
                body.get("version") != "1" or body.get("trace",{}).get("task_id") != task_id or
                not body["trace"].get("parent_event_id") or not isinstance(args,dict) or set(args) != {"action","scan_id"}):
            raise ValueError("invalid_scan_task_binding")
        task = request(self.agent+"/agent/tasks?"+urlencode({"id":task_id}))
        steps = task.get("steps") or []
        step = steps[int(number)-1] if int(number) <= len(steps) else {}
        if (task.get("id") != task_id or step.get("tool") != "manage_scan_session" or step.get("version") != "1" or
                step.get("operation_id") != op or step.get("args") != args):
            raise ValueError("invalid_scan_task_binding")
        with self.lock:
            receipt = self.scans.prior_command(op)
            if receipt:
                if receipt["action"] != args["action"] or (args["scan_id"] != "current" and receipt["scan_id"] != args["scan_id"]):
                    raise ValueError("scan_operation_conflict")
                return self.reply(op,"SUCCEEDED",evidence=receipt)
            if task.get("state") not in ("RUNNING","WAITING"):
                raise ValueError("scan_task_not_running")
            scan_id = args["scan_id"]
            if scan_id == "current":
                scan_id = task_id if args["action"] == "start" else (self.scans.current() or {}).get("scan_id")
            receipt = self.scans.command(dict(action=args["action"],scan_id=scan_id,operation_id=op))
            return self.reply(op,"SUCCEEDED",evidence=receipt)

    def scan_view(self, scan_id=None, *, tile=None, view=None):
        if view == "local":
            snapshot = self.scans.read(scan_id)["session"]
            reply = dict(schema_version=1,scan_id=scan_id,revision=snapshot["revision"])
            for k in ("frame","epoch_ns","map_source","pose_source","source_node","clock_domain"):
                if k in snapshot:
                    reply[k] = snapshot[k]
            current = self._scan_live
            if (snapshot["state"] == "OPEN" and current and current[0] == scan_id and
                    str(current[1]["stamp"]) == snapshot.get("last_grid_ns") and
                    time.monotonic()-current[2] <= 1.4):
                snap = current[1]
                reply["local_grid"] = dict(materialize_grid_cells_list(snap["grid"]), stamp_ns=str(snap["stamp"]))
                reply["pose"] = dict(snap["pose"], stamp_ns=str(snap["pose_stamp_ns"]))
            return reply
        return self.scans.read(scan_id,tile=tile,overview=view == "overview")

    def advance_scan(self, meta, snap):
        scan_id, state = meta["scan_id"], meta["state"]
        if state == "RESETTING":
            self.scans.transition(scan_id, state, "FAULT", fault="scan_reset_result_unknown")
            return
        if not snap or state not in ("STARTING","OPEN"):
            return
        try:
            if state == "STARTING":
                source = self.config.get("scan_source") or self.config.get("survey_execution") or self.config.get("floor_survey") or {}
                if (not source.get("source_node") or snap.get("map_owner") != source["source_node"] or
                        snap.get("pose_owner") != source["source_node"] or not snap.get("map_source") or
                        not snap.get("pose_source") or snap["grid"]["frame"] != source.get("frame") or
                        snap["pose"].get("frame") != source.get("frame") or not snap.get("clock_domain") or
                        not snap.get("map_epoch_ns") or
                        (self.config.get("calibration_provenance") or {}).get("source") != "verified_calibration_receipt"):
                    raise ValueError("scan_registered_map_base_pose_required")
                if (abs(snap["pose"]["speed"]) > .02 or abs(snap["pose"]["yaw_rate"]) > .04 or
                        any(r.get("active") for r in self.rows.values())):
                    return
                if not self.scans.transition(scan_id,state,"RESETTING"):
                    return
                state = "RESETTING"
                epoch = self.rover.begin(require_reset=True)
                self.scans.transition(scan_id,state,"OPEN",frame=source["frame"],epoch_ns=str(epoch),
                                      map_source=snap["map_source"],pose_source=snap["pose_source"],
                                      source_node=source["source_node"],clock_domain=snap["clock_domain"],
                                      calibration_id=self.config["calibration_id"], robot_id=self.config["robot_id"])
            else:
                if "last_grid_ns" not in meta and snap["stamp"] <= int(meta["epoch_ns"]):
                    return
                owner = next((r for r in reversed(self.rows.values()) if r.get("scan_id") == scan_id), None)
                if self.scans.integrate(scan_id,snap,markers=owner["markers"] if owner else None):
                    self._scan_live = (scan_id,snap,time.monotonic())
        except (KeyError,TypeError,ValueError,OSError,RuntimeError) as error:
            self.scans.transition(scan_id,state,"FAULT",fault=str(error)[:200])

    def event(self, row, kind, detail, **data):
        sequence = row["events"][-1]["seq"]+1 if row["events"] else 1
        row["updated"] = time.time()
        row["events"].append(dict(seq=sequence, stamp=row["updated"], kind=kind, detail=detail, data=data))
        row["events"] = row["events"][-180:]
        self.save()

    def service(self, row, name, body):
        timeout_s = 25.0 if name == TOPOLOGY_PATROL else (.65 if name == "navigation.public_scope" else 4.5)
        pin = ServiceSnapshot(self.directory).pin(name)
        endpoint = pin["endpoint"]
        use_inproc = _resolve_inprocess_handler(endpoint, expected_pin=pin) is not None
        payload = body if use_inproc else pack_payload_grids_wire(body, use_shm=False)
        reply = request(endpoint, payload, timeout=timeout_s, allow_inprocess=use_inproc, expected_pin=pin)
        latest = ServiceSnapshot(self.directory).pin(name)
        if latest["binding"] != pin["binding"]:
            raise ValueError("provider_binding_changed")
        row["bindings"][name] = {"plugin_id": pin["plugin_id"], "version": pin["plugin_version"],
                                  "binding": pin["binding"]}
        return reply

    def _semantic_projection(self, selected):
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
        cached = self._semantic_cache.get(selected.get("id"))
        if cached and cached["sig"] == sig:
            base = cached["base"]
        else:
            try:
                base = _synthesize_semantic_base(selected, grid, self.config)
            except ValueError:
                return None, None
            if len(self._semantic_cache) >= 16:
                self._semantic_cache.pop(next(iter(self._semantic_cache)), None)
            self._semantic_cache[selected.get("id")] = {"sig": sig, "base": base}
        archived = selected.get("status") in TERMINAL or selected.get("kind") == "map_import"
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
        scene = _build_mission_scene(selected, grid, base["source_ref"], base["stamp_ns"])
        return costmap, scene

    def _long_horizon_summary(self, selected):
        if selected.get("kind") == "map_import":
            loc_id = (selected.get("evidence") or {}).get("locomotion_profile") or self.config.get("locomotion_profile", "lingao_wheeled")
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
        loc_id = selected.get("locomotion_profile") or self.config.get("locomotion_profile", "lingao_wheeled")
        prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
        traveled = round(float(selected.get("distance_traveled_m", 0.0)), 2)
        planned = round(float(selected.get("planned_total_m", 0.0)), 2)
        end_ts = selected.get("finished_at") or (selected.get("updated") if selected.get("status") in TERMINAL else time.time())
        created = selected.get("created") or end_ts
        elapsed_s = round(max(0.0, float(end_ts) - float(created)), 1)
        rem_legs = len(selected.get("relay_queue") or []) + (1 if selected.get("status") not in TERMINAL and selected.get("goal") else 0)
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

    def _build_diagnosis(self, selected):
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
        loc_id = selected.get("locomotion_profile") or self.config.get("locomotion_profile", "lingao_wheeled")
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

    def _source_map_row(self, selected):
        if not selected:
            return None
        if selected.get("kind") in ("survey", "map_import"):
            return selected
        ref = selected.get("map_ref")
        if isinstance(ref, dict) and ref.get("id"):
            for row in reversed(list(self.rows.values())):
                if row.get("kind") in ("survey", "map_import") and row.get("map_ref") == ref:
                    return row
        return None

    def _build_map_atlas(self, selected, sem_costmap):
        if not selected:
            return None
        source_row = self._source_map_row(selected) or selected
        evidence = selected.get("evidence") if isinstance(selected.get("evidence"), dict) else {}
        src_evidence = source_row.get("evidence") if isinstance(source_row.get("evidence"), dict) else {}
        cal_id = (
            evidence.get("calibration_id")
            or src_evidence.get("calibration_id")
            or (selected.get("publish_input") or {}).get("calibration_id")
            or self.config.get("calibration_id")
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

        # 2. Multi-view semantic landmarks with deduplicated camera viewpoints & entrance poses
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

        # 3. Safety envelope, avoid masks & calibration provenance
        avoid_src = selected.get("avoid") or source_row.get("avoid") or []
        avoid_regions = [
            {"center": [round(float(a["center"][0]), 3), round(float(a["center"][1]), 3)],
             "radius": round(float(a["radius"]), 3)}
            for a in avoid_src[:48]
            if isinstance(a, dict) and isinstance(a.get("center"), list) and len(a["center"]) == 2 and finite(a.get("radius"))
        ]
        rad_m = float(self.config.get("radius", 0.30))
        margin_m = float(self.config.get("clearance_margin_m", 0.25) or 0.0)

        # 6. Topological walk_graph + structures (published or auto-derived from confirmed landmarks)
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
            "robot_id": str(self.config.get("robot_id", "lingao.wheeled")),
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

    def _floor_view(self, key, *, lock_timeout=-1):
        with self._projection_lock(lock_timeout):
            rows = list(reversed(self.rows.values()))
            tasks = []
            for r in rows:
                item = {k:r[k] for k in ("id","text","status")}
                policy = (r.get("floor") or {}).get("policy", {})
                item.update({k:policy[k] for k in ("site_id","floor_id") if policy.get(k)})
                if r.get("map_ref"):
                    item.update(map_ref=deepcopy(r["map_ref"]), map_status=(r.get("evidence") or {}).get("map_status"))
                tasks.append(item)
            group = [r for r in rows if key is None or key in (r["id"], r.get("task_id"))]
            row = next((r for r in group if r["status"] not in TERMINAL), group[0] if group else None)
            reply = dict(environment=self.config.get("environment"), tasks=tasks, mission=None)
            if not row:
                return reply
            mission = {k:deepcopy(row[k]) for k in ("id","task_id","status","phase","map_ref","markers","coverage")
                       if k in row}
            if row.get("scan_id"):
                mission["scan_id"] = row["scan_id"]
            reply["mission"] = mission
            floor = row.get("floor")
            if not floor or not floor["track"] or floor.get("fault"):
                mission["error"] = (floor or {}).get("fault") or "registered_floor_survey_unavailable"
                return reply
            trail = [[str(t),x,y] for t,x,y in floor["track"]]
            stop = dict(floor["stop"]) if floor.get("stop") else None
            if stop:
                for name in ("first_stamp_ns","last_stamp_ns"):
                    stop[name] = str(stop[name])
            farthest = [str(floor["farthest"][0]), *floor["farthest"][1:]]
            route = deepcopy(floor.get("route"))
            if route:
                route["farthest"] = farthest
            detail = dict(registered=True, stage=row["phase"], frame=floor["frame"], epoch_ns=str(floor["epoch_ns"]),
                          map_source=floor["grid_publisher"], pose_source=floor["pose_publisher"],
                          source_node=floor["policy"]["source_node"], calibration_id=floor["calibration_id"],
                          clock_domain=floor["clock_domain"], last_grid_ns=str(floor["last_grid_ns"]),
                          last_pose_ns=str(floor["last_pose_ns"]), measured_trail=trail, start=trail[0],
                          farthest=farthest, return_receipt=stop, route=route, map_load_verified=False)
            detail.update({k:floor["policy"][k] for k in ("site_id","floor_id") if floor["policy"].get(k)})
            mission["floor_survey"] = detail
            mission["scan_session"] = detail
            ref = row.get("map_ref") if row["status"] in TERMINAL else None
            if not ref:
                grid = materialize_grid_cells_list(deepcopy(row.get("grid")))
                live = self._floor_live
                if row["status"] not in TERMINAL and live and live[0] == row["id"]:
                    snap = live[1]
                    detail["local_grid"] = dict(materialize_grid_cells_list(deepcopy(snap["grid"])), stamp_ns=str(snap["map_header_ns"]))
                    detail["pose"] = dict(snap["pose"], stamp_ns=str(snap["pose_header_ns"]))
        if ref:
            try:
                loaded = self.service({"bindings":{}}, LOAD, {"map_id":ref["id"], "revision":ref["revision"]})
                if (loaded.get("status") != "ok" or loaded.get("map_ref") != ref or
                        loaded["manifest"]["metadata"].get("survey_provenance") !=
                        row["pending_navigation_map"]["survey_provenance"]):
                    raise ValueError("floor_published_map_readback_mismatch")
                grid = materialize_grid_cells_list(loaded["grid"])
                detail["map_load_verified"] = True
            except (OSError, ValueError, KeyError, TypeError, PluginUnavailable) as error:
                mission["error"] = "floor_map_load_unavailable: " + str(error)[:100]
                return reply
        if grid:
            grid["origin_x"], grid["origin_y"], grid["origin_yaw"] = grid.pop("origin")
            mission["grid"] = grid
        return reply

    @staticmethod
    def _select_status_row(rows, key):
        if not key:
            return (next((r for r in rows.values() if r["status"] not in TERMINAL), None)
                    or next(iter(reversed(rows.values())), None))
        selected = rows.get(key)
        if selected is None:
            selected = next((r for r in reversed(rows.values()) if r.get("kind") == "map_import"
                             and (r.get("map_ref") or {}).get("id") == key), None)
        group = [r for r in rows.values() if r.get("task_id") == key]
        if len(group) > 1 or (selected is None and group):
            return next((r for r in group if r["status"] not in TERMINAL), None) or group[-1]
        return selected

    def show(self, key=None, *, floor_view=False, published_view=False, lock_timeout=-1):
        if floor_view:
            return self._floor_view(key, lock_timeout=lock_timeout)
        private = {"observations", "candidates", "resume_after", "area", "active", "visited", "avoid",
                   "last_plan", "pending_seen", "retries", "loaded", "publish_input",
                   "semantic_layers", "last_route_semantic", "relay_queue", "walk_graph",
                   "corridor_graph_mode", "diagnosis_override", "promoted_navigation_map",
                   "raw_map_subgrid", "reloc_matcher_cache", "floor", "pending_navigation_map",
                   "scene_graph", "rejected_dynamic"}
        with self._projection_lock(lock_timeout):
            if published_view:
                sources = self._active_map_source({})
                selected = sources[0] if len(sources) == 1 else None
            else:
                selected = self._select_status_row(self.rows, key)
            mission = None
            if selected:
                sem_costmap, sem_scene = self._semantic_projection(selected)
                mission = deepcopy({k: v for k, v in selected.items() if k not in private})
                mission["bounds"] = selected.get("area")
                mission["long_horizon"] = self._long_horizon_summary(selected)
                mission["map_atlas"] = self._build_map_atlas(selected, sem_costmap)
                diagnosis = self._build_diagnosis(selected)
                if diagnosis is not None:
                    mission["diagnosis"] = diagnosis
                if sem_costmap is not None:
                    mission["semantic_costmap"] = sem_costmap
                if sem_scene is not None:
                    mission["semantic_scene"] = sem_scene
                tracking = (selected.get("active") or {}).get("tracking")
                if tracking and selected["phase"] == "NAVIGATING" and 0 <= time.time() - tracking["received"] < 1.5:
                    mission["tracking"] = dict(tracking)
                if mission.get("grid"):
                    g = materialize_grid_cells_list(mission["grid"])
                    g["origin_x"], g["origin_y"], g["origin_yaw"] = g.pop("origin")
                    mission["grid"] = g
            tasks = [{k: row[k] for k in ("id", "text", "status")} for row in reversed(self.rows.values())]
            aliases = self.config.get("area", {}).get("aliases", [])
            env_name = self.config.get("environment", "simulation")
            return dict(environment=env_name, area=next(iter(aliases), None), mission=mission, tasks=tasks)

    def poll(self, kind, body):
        from edge_contracts.scene_graph import validate_entity_binding
        op = body["operation_id"]
        key, separator, step = op.rpartition("/step/")
        trace = body.get("trace", {})
        args = body["arguments"]
        field = "area" if kind == "survey" else ("mode" if kind == "relocalize" else "place")
        target = args.get(field)
        version = body["version"]
        supported = ("1", "2", "3", "4", "5", "6", "6.1", "6.2") if kind == "navigate" else (("1",) if kind == "relocalize" else ("1", "2", "3", "3.1"))
        binding = validate_entity_binding(body["entity_binding"]) if "entity_binding" in body else None
        if binding and (kind != "navigate" or version != "6.2"):
            return self.reply(op, "BLOCKED", "所选工具版本不支持地图实体绑定", evidence={"code":"entity_binding_mismatch"})
        max_len = 360 if kind == "navigate" else 120
        step_num = int(step) if step.isdecimal() else 0
        row_key = key if step_num == 1 else f"{key}.step.{step_num}"
        if (version not in supported or not ID.fullmatch(key) or not ID.fullmatch(row_key)
                or not separator or not (1 <= step_num <= 16)
                or trace.get("task_id") != key or not trace.get("parent_event_id")
                or set(args) != {field} or not isinstance(target, str) or not 0 < len(target) <= max_len):
            raise ValueError("invalid_task_binding")
        with self.lock:
            existing = self.rows.get(row_key)
        if not existing:
            source = request(self.agent+"/agent/tasks?"+urlencode({"id":key, "limit":1}))
            steps = source.get("steps", [])
            tool = {"survey": "survey_area", "navigate": "navigate_survey_place", "relocalize": "relocalize_outdoor_pose"}[kind]
            step_item = steps[step_num - 1] if isinstance(steps, list) and len(steps) >= step_num else {}
            if kind == "navigate" and source.get("entity_binding") != binding:
                return self.reply(op, "BLOCKED", "实体绑定与任务所有者的记录不一致", evidence={"code":"entity_binding_mismatch"})
            if (source.get("id") != key or not isinstance(step_item, dict)
                    or step_item.get("operation_id") != op
                    or step_item.get("tool") != tool or step_item.get("args") != args or step_item.get("version") != version
                    or source.get("state") not in {"RUNNING", "WAITING"}):
                raise ValueError("agent_intent_unavailable")
            planner_source = source.get("provider") or source.get("planner") or "local"
            with self.lock:
                existing = self.rows.get(row_key)
                if not existing:
                    if any(row["status"] not in TERMINAL or row.get("active")
                           for row in self.rows.values()):
                        return self.reply(op, "BLOCKED", "该机体已有任务或尚在对账")
                    existing = self.create(row_key, op, source["text"], trace, kind, target, version,
                                           planner_source=planner_source, task_id=key, entity_binding=binding,
                                           monitor_agent=(kind == "navigate" and version == "6.2"))
                    issue = self._bound_map_issue(existing, check_marker=True)
                    if issue:
                        self.finish(existing, "BLOCKED", "BLOCKED", _map_selection_message(issue), code=issue)
        with self.lock:
            if existing.get("entity_binding") != binding:
                return self.reply(op, "BLOCKED", "原操作的实体绑定与请求不同", evidence={"code":"entity_binding_mismatch"})
            if (existing["operation_id"], existing["kind"], existing["target"], existing.get("tool_version","1")) != (op, kind, target, version):
                raise ValueError("operation_identity_conflict")
            if existing["status"] == "SUCCEEDED":
                return self.reply(op, "SUCCEEDED", evidence=existing["evidence"])
            if existing["status"] in TERMINAL:
                return self.reply(op, existing["status"], existing.get("reason", "现场任务未完成"),
                                  evidence=existing.get("evidence"))
            return self.reply(op, "RUNNING")

    def preview(self, body):
        """Read-only route dry-run over the active published map without creating or dispatching motion."""
        op = body.get("operation_id")
        args = body.get("arguments")
        version = body.get("version", "1")
        if (version not in ("1", "1.1") or not isinstance(op, str) or not 0 < len(op.strip()) <= 240
                or not isinstance(args, dict) or set(args) != {"place"}
                or not isinstance(args.get("place"), str) or not 0 < len(args["place"].strip()) <= 360):
            raise ValueError("invalid_preview_request")
        target = args["place"].strip()
        from edge_contracts.scene_graph import validate_entity_binding
        binding = validate_entity_binding(body["entity_binding"]) if "entity_binding" in body else None
        if binding and (version != "1.1" or target not in (binding["label"], _bound_query(binding))):
            return self.reply(op, "BLOCKED", "点选的地图实体与试算目标不匹配", evidence={"code":"entity_binding_mismatch"})
        with self.lock:
            cached = self._preview_receipts.get(op)
            if cached is not None:
                if cached["place"] != target or cached.get("entity_binding") != binding:
                    raise ValueError("preview_operation_conflict")
                return deepcopy(cached["reply"])
            sources = self._active_map_source({})
            unavail_ids = sorted(self.unavailable_entity_ids)
        if len(sources) != 1:
            reply = self.reply(op, "BLOCKED", "未找到唯一的已发布导航地图，无法执行只读路线试算")
            return reply
        source = sources[0]
        ref = source["map_ref"]
        probe = {"bindings": {}}
        publication = self.service(probe, LOAD, {"map_id": ref["id"], "revision": ref["revision"]})
        if publication.get("status") != "ok" or publication.get("map_ref") != ref:
            raise ValueError("map_load_binding_mismatch")
        snap = self.rover.snapshot()
        pub_grid = Grid(publication["grid"])
        manifest = publication.get("manifest") or {}
        meta = manifest.get("metadata") if isinstance(manifest.get("metadata"), dict) else {}
        start_xy, issue = _preview_start(snap, ref, meta)
        if start_xy is None:
            cause = getattr(self.rover, "observation_issue", None)
            if not snap and isinstance(cause, dict) and cause.get("reason") == "frame_mismatch":
                issue = "frame_mismatch"
            detail = ("定位坐标系与发布地图未配准，无法确定试算起点" if issue == "frame_mismatch"
                      else "缺少新鲜的定位位姿，无法确定试算起点")
            return self.reply(op, "BLOCKED", detail,
                              evidence={"mode":"route_preview","motion_dispatched":False,"map_ref":ref,"code":issue})
        if binding and not _selected_marker(binding, publication):
            code = "map_revision_changed" if (binding["map_id"], binding["map_revision"]) != (ref["id"], ref["revision"]) else "entity_binding_mismatch"
            return self.reply(op, "BLOCKED", _map_selection_message(code), evidence={"code":code,"motion_dispatched":False})
        walk_graph = manifest.get("walk_graph") or meta.get("walk_graph")
        resolve_req = {"map_ref": ref, "query": _bound_query(binding) if binding else target, "semantic": publication["semantic"]}
        if binding or isinstance(publication.get("scene_graph"), dict):
            resolve_req["use_scene_graph"] = True
            resolve_req["scene_graph"] = publication.get("scene_graph")
            resolve_req["robot_pose"] = [float(start_xy[0]), float(start_xy[1])]
            if isinstance(walk_graph, dict):
                resolve_req["walk_graph"] = walk_graph
            if unavail_ids:
                resolve_req["unavailable_entity_ids"] = unavail_ids
        resolution = self.service(probe, RESOLVE, resolve_req)
        if binding and (resolution.get("state") != "resolved" or resolution.get("entity_id") != binding["entity_id"]):
            return self.reply(op, "BLOCKED", "试算结果与点选实体不符", evidence={"code":"entity_binding_mismatch"})
        if resolution.get("state") not in ("resolved", "resolved_set"):
            reason = {
                "unknown": "地图中没有与该名称匹配的地点",
                "ambiguous": "该名称对应多个地点，请补充区域或指定编号",
                "unconfirmed": "匹配到的地点尚未完成多视角核验",
                "unavailable": "地点停靠位不可用",
                "all_unavailable": "匹配到的同类设施当前全部不可用",
            }.get(resolution.get("state"), "目标地点无法解析")
            return self.reply(op, "BLOCKED", reason, evidence={"mode": "route_preview", "motion_dispatched": False, "map_ref": ref, "destination": resolution})
        first_cand = (
            (resolution.get("entities") or resolution.get("candidates") or [None])[0]
            if resolution["state"] == "resolved_set"
            else resolution
        )
        goal_pose = first_cand.get("entrance_pose") if isinstance(first_cand, dict) else None
        if not (isinstance(goal_pose, list) and len(goal_pose) >= 2):
            return self.reply(op, "BLOCKED", "目标缺少已核验入口坐标", evidence={"mode": "route_preview", "motion_dispatched": False, "map_ref": ref, "destination": resolution})
        goal_xy = [float(goal_pose[0]), float(goal_pose[1])]
        live_grid = snap["grid"]
        registered_window = live_grid["frame"] != pub_grid.frame
        if registered_window:
            # The live scan remains the owner of present-day obstacles, including after registration.
            context = {"alignment_target":{"ref":ref, "enu_origin":meta.get("enu_origin")}}
            transform = _active_t_map_odom(snap, context)
            live_grid = {**live_grid, "frame":pub_grid.frame, "origin":transform.transform_grid_origin(live_grid["origin"])}
        route_plan = self.service(probe, ROUTE, dict(
            published_grid=publication["grid"],
            live_grid=live_grid,
            pose=start_xy,
            observed_prefix=self.config.get("observed_prefix", False),
            allow_live_window=registered_window or bool(self.config.get("allow_live_window", False)),
            goal=goal_xy,
            bounds=list(source.get("area") or [-250.0, -250.0, 250.0, 250.0]),
            footprint_radius=self.config["radius"],
            clearance_margin_m=self.config.get("clearance_margin_m", 0.0),
            max_step=self.config["max_step"],
            avoid=publication.get("avoid", []),
            execution_mode=self.config.get("execution_mode", "waypoint"),
            rejected=[],
        ))
        pts = route_plan.get("global_path") or route_plan.get("path") or []
        evidence = {
            "mode": "route_preview",
            "motion_dispatched": False,
            "start_pose": {"xy": start_xy, "frame": ref["frame"], "stamp_ns": str(snap["pose_stamp_ns"])},
            "map_ref": ref,
            "destination": resolution,
            "route_state": route_plan.get("state"),
            "planned_path": pts,
            "through_points": route_plan.get("through_points") or pts,
            "planned_length_m": round(_polyline_length(pts), 3) if len(pts) >= 2 else 0.0,
            "estimated_travel_time_s": None,
            "travel_time_reason": "no_verified_route_speed",
            "bindings": probe["bindings"],
        }
        if route_plan.get("state") not in ("WAYPOINT", "COMPLETE"):
            reply = self.reply(op, "BLOCKED", "当前地图与净空约束下无可行试算路线", evidence=evidence)
            return reply
        reply = self.reply(op, "SUCCEEDED", evidence=evidence)
        with self.lock:
            if binding and self._bound_map_issue({"entity_binding": binding, "target": target}):
                return self.reply(op, "BLOCKED", "试算期间点选地图修订已改变", evidence={"code":"map_revision_changed"})
            if binding:
                evidence["entity_binding"] = binding
            self._preview_receipts[op] = {"place": target, "entity_binding": binding, "reply": deepcopy(reply)}
            while len(self._preview_receipts) > 64:
                self._preview_receipts.popitem(last=False)
        return reply

    def register_hd_map(self, body):
        ref_in = body.get("map_ref")
        promote = body.get("promote", True)
        op = body.get("operation_id")
        if (not isinstance(ref_in, dict) or not ID.fullmatch(str(ref_in.get("id") or "")) or type(promote) is not bool
                or op is not None and (not isinstance(op,str) or not op.strip() or len(op)>240)):
            raise ValueError("invalid_hd_map_ref")
        probe = {"bindings": {}}
        loaded = self.service(probe, LOAD, {
            "map_id": ref_in["id"],
            "revision": ref_in.get("revision"),
            "include_reloc_anchors": True,
        })
        ref = loaded["map_ref"]
        if loaded.get("status") != "ok" or any(ref_in.get(k) is not None and ref_in[k]!=ref.get(k)
                                                 for k in ("id","revision","frame","digest")):
            raise ValueError("hd_map_verification_mismatch")
        key = "@map/"+ref["id"]+"/"+ref["revision"]
        op = op or key+("/promote" if promote else "/register")
        receipt = {"status":"ok","map_ref":ref,"promoted":promote,"landmark_count":len(loaded.get("semantic") or [])}
        manifest = loaded.get("manifest") or {}
        meta = manifest.get("metadata") if isinstance(manifest.get("metadata"), dict) else manifest
        grid = loaded["grid"]
        g_obj = Grid(grid)
        bounds = meta.get("bounds") or manifest.get("bounds") or [
            round(g_obj.ox, 2),
            round(g_obj.oy, 2),
            round(g_obj.ox + g_obj.width * g_obj.resolution, 2),
            round(g_obj.oy + g_obj.height * g_obj.resolution, 2),
        ]
        known = sum(1 for c in g_obj.cells if c >= 0)
        total_cells = len(g_obj.cells)
        markers = [
            dict(
                id=m["entity_id"],
                entity_id=m["entity_id"],
                label=m["name"],
                x=(m.get("entrance_pose") or m["anchor"])[0],
                y=(m.get("entrance_pose") or m["anchor"])[1],
                status=m["state"],
                entrance=m.get("entrance_pose"),
                environment=m.get("environment"),
                zone_label=m.get("zone_label"),
                aliases=m.get("aliases", []),
            )
            for m in (loaded.get("semantic") or [])
        ]
        with self.lock:
            for old in self.rows.values():
                if old.get("kind") == "map_import" and op in old.get("registration_ops",{}):
                    prior = old["registration_ops"][op]
                    if prior != receipt:
                        raise ValueError("map_registration_operation_conflict")
                    return deepcopy(prior)
            # Old records used map IDs as task keys. Preserve real tasks, including equal IDs.
            legacy = self.rows.get(ref["id"]) or {}
            if legacy.get("kind") == "map_import" and legacy.get("map_ref",{}).get("revision"):
                previous = self.rows.pop(ref["id"])
                self.rows["@map/"+ref["id"]+"/"+previous["map_ref"]["revision"]] = previous
            old = self.rows.get(key,{})
            if promote:
                for prior in self.rows.values():
                    prior.pop("promoted_navigation_map", None)
            row = dict(
                id=ref["id"],
                kind="map_import",
                text=f"FAST-LIVO2+GPS 高精地图 ({ref['id']})",
                status="SUCCEEDED",
                phase="MAP_PUBLISHED",
                created=time.time(),
                updated=time.time(),
                events=[],
                map_ref=ref,
                area=bounds,
                grid=grid,
                coverage={"known": known, "total": total_cells, "unknown": total_cells - known},
                markers=markers,
                evidence=manifest,
                registration_ops={**old.get("registration_ops",{}),op:receipt},
                promoted_navigation_map=promote or old.get("promoted_navigation_map",False),
            )
            if isinstance(loaded.get("semantic_layers"), dict):
                row["semantic_layers"] = loaded["semantic_layers"]
            if isinstance(loaded.get("scene_graph"), dict):
                row["scene_graph"] = loaded["scene_graph"]
            if isinstance(loaded.get("indoor_reloc_grid"), dict):
                row["indoor_reloc_grid"] = loaded["indoor_reloc_grid"]
                row["indoor_reloc_anchors"] = loaded.get("indoor_reloc_anchors") or []
            self.rows[key] = row
            self.save()
        return deepcopy(receipt)

    def set_scene_availability(self, body):
        """Update runtime unavailable/busy facility IDs without mutating the immutable map (SDD-082)."""
        raw = body.get("unavailable_entity_ids")
        if not isinstance(raw, list) or len(raw) > 256 or not all(isinstance(x, str) and 0 < len(x) <= 120 for x in raw):
            raise ValueError("invalid_unavailable_entity_ids")
        with self.lock:
            self.unavailable_entity_ids = set(raw)
            return {"status": "ok", "unavailable_entity_ids": sorted(self.unavailable_entity_ids)}

    @staticmethod
    def reply(op, state, detail="", evidence=None):
        result = {"operation_id": op, "state": state}
        if evidence is not None:
            result["evidence"] = evidence
        if detail:
            result.update(detail=detail, error={"code":(evidence or {}).get("code", "exploration.operation_incomplete"), "message":detail})
        return result

    def create(self, key, op, text, trace, kind, target, version="1", *, planner_source="local", task_id=None,
               entity_binding=None, monitor_agent=False):
        loc_profile = self.config.get("locomotion_profile", "lingao_wheeled")
        row = dict(id=key, task_id=task_id or key, operation_id=op, text=text, kind=kind, target=target, tool_version=version, trace=trace,
                   status="RUNNING", phase="ADMITTED", created=time.time(), updated=time.time(), events=[],
                   coverage={"known":0, "total":0, "unknown":0}, grid=None, pose=None, map_ref=None, frontier=None,
                   path=[], markers=[], candidates=[], observations=[], active=None, anomaly=None, history=[],
                   visited=[], avoid=[], sequence=0, steps=0, bindings={}, retries=0, stagnant=0,
                   distance_traveled_m=0.0, planned_total_m=0.0, locomotion_profile=loc_profile,
                   current_surface="paved", planner_source=planner_source, tour_stops=[])
        self.rows[key] = row
        if entity_binding:
            row["entity_binding"] = dict(entity_binding)
        if monitor_agent:
            row["monitor_agent"] = True
        self.event(row, "task_admitted", "Agent 已绑定原任务与工具", operation_id=op, tool=kind,
                   planner_source=planner_source, locomotion_profile=loc_profile)
        return row

    def intervene(self, body):
        key, issue, decision = (body[k] for k in ("task_id", "anomaly_id", "decision"))
        if not ID.fullmatch(key) or not ID.fullmatch(issue) or decision not in {"skip", "retry"}:
            raise ValueError("invalid_operator_decision")
        with self.lock:
            row = self.rows.get(key)
            if not row:
                raise KeyError(key)
            if any(item["id"] == issue and item["decision"] == decision for item in row["history"]):
                return self.show(key)
            anomaly = row["anomaly"]
            if (row["status"] != "WAITING_OPERATOR" or row["active"] or not anomaly or anomaly["id"] != issue):
                raise ValueError("anomaly_is_not_waiting")
            snapshot = self.rover.snapshot()
            if snapshot is None or abs(snapshot["pose"]["speed"]) > .025 or abs(snapshot["pose"]["yaw_rate"]) > .05:
                raise ValueError("stop_or_observation_unverified")
            row["history"].append({"id":issue, "decision":decision, "xy":anomaly["xy"]})
            if decision == "skip":
                row["avoid"].append({"center":anomaly["xy"], "radius":.33})
                row["anomaly"] = None
            else:
                anomaly.update(status="reviewing", attempts=0, viewpoints=[])
            row.update(status="RUNNING", phase="RESUMED", stagnant=0, resume_after=snapshot["stamp"])
            self.event(row, "resumed", "处理决定已接纳，原任务继续", decision=decision, anomaly_id=issue,
                       operation_id=row["operation_id"], xy=anomaly["xy"])
            return self.show(key)

    def finish(self, row, status, phase, reason, **evidence):
        row.update(status=status, phase=phase, reason=reason, path=[], route_curve=None, frontier=None,
                   finished_at=time.time())
        for key in ("entity_binding", "stop_witness", "motion_operation_id"):
            if row.get(key):
                evidence[key] = deepcopy(row[key])
        if "motion_dispatched" not in evidence:
            evidence["motion_dispatched"] = bool(row.get("motion_operation_id") or row.get("visited"))
        if evidence:
            row["evidence"] = evidence
        self.event(row, "finished", reason, status=status, **evidence)

    def tick(self):
        if time.monotonic() < self.next_tick:
            return
        self.next_tick = time.monotonic()+.30
        with self.lock:
            try:
                active_scan = self.scans.current()
                if active_scan:
                    self.advance_scan(active_scan,self.rover.snapshot())
                self._scan_storage_fault = None
            except sqlite3.Error as error:
                self._scan_storage_fault = str(error)
            row = next((v for v in self.rows.values() if v["status"] not in TERMINAL), None)
            if row is None:
                for item in reversed(self.rows.values()):
                    if item.get("pending_navigation_map") and not item.get("map_ref") and time.monotonic() >= self._next_scan_publish:
                        if self.publish_sealed_window(item):
                            self._next_scan_publish = time.monotonic()+5
                            break
                return
            try:
                self.advance(row)
            except (OSError, ValueError, KeyError, TypeError, PluginUnavailable) as error:
                row["retries"] += 1
                if row["active"]:
                    self.reconcile(row, "后端响应中断，核对原移动", cancel=True)
                elif row["retries"] >= 5:
                    proof = {}
                    if row["kind"] == "navigate" and not row.get("loaded"):
                        row["destination"] = dict(state="unavailable", query=row["target"], map_ref=row.get("map_ref"),
                                                  candidates=[], reason=str(error)[:160])
                        proof["destination"] = row["destination"]
                    self.finish(row, "BLOCKED", "BLOCKED", "能力或观测不可用："+str(error)[:220], **proof)
                elif row["retries"] == 1:
                    self.event(row, "waiting", "等待可用的观测或插件", reason=str(error)[:160])

    def _agent_motion_permitted(self, row):
        """Poll the task owner even when PAUSED suppresses further tool calls."""
        if not row.get("monitor_agent"):
            return True
        key = row["task_id"]
        now = time.monotonic()
        cached = getattr(self, "_last_agent_motion_state", None)
        if cached is None or cached[0] != row["operation_id"] or now >= cached[1]:
            try:
                fact = request(self.agent + "/agent/tasks?" + urlencode({"id": key, "limit": 1}), timeout=.5)
                steps = fact.get("steps") or []
                matching = any(s.get("operation_id") == row["operation_id"] for s in steps if isinstance(s, dict))
                state = fact.get("state") if fact.get("id") == key and matching else None
            except (TimeoutError, OSError, ValueError):
                state = None
            cached = self._last_agent_motion_state = (row["operation_id"], now + .35, state)
        return cached[2] in ("RUNNING", "WAITING")

    def advance(self, row):
        authorized = self._agent_motion_permitted(row)
        map_issue = self._bound_map_issue(row)
        active = row.get("active")
        if active and (not authorized or map_issue or active.get("agent_hold")):
            active["agent_hold"] = True
            return self.reconcile(row, "点选地图已更新" if map_issue else "暂停派发并核对原动作", cancel=True)
        if map_issue:
            return self.finish(row, "BLOCKED", "BLOCKED", "点选的地图修订已改变", code=map_issue)
        if not authorized:
            row.setdefault("agent_hold_since", time.time())
            if row["phase"] != "AGENT_HOLD":
                row["phase"] = "AGENT_HOLD"
                self.event(row, "agent_hold", "等待任务所有者恢复派发")
            return
        if "agent_hold_since" in row:
            row["agent_hold_seconds"] = row.get("agent_hold_seconds", 0) + max(0, time.time() - row.pop("agent_hold_since"))
            self.event(row, "agent_resumed", "已核对原操作，依据当前位置恢复剩余路线")
        snapshot = self.rover.snapshot()
        floor = row.get("floor")
        if floor:
            if row.get("scan_id"):
                active_scan = None if self._scan_storage_fault else self.scans.current()
                if not active_scan or active_scan["scan_id"] != row["scan_id"] or active_scan["state"] == "FAULT":
                    floor["fault"] = "active_scan_closed_or_faulted"
                elif active_scan["state"] == "PAUSED":
                    if row["active"]:
                        floor["pause_operation"] = row["active"]["id"]
                        return self.reconcile(row, "扫描会话已暂停，核对原动作并停车", cancel=True)
                    return
                elif snapshot and active_scan.get("pause_sequence",0) != floor.get("pause_sequence",0):
                    anchor = floor.get("pause_stop_anchor") or active_scan.get("pause_anchor") or {}
                    pose = snapshot["pose"]
                    if (active_scan.get("resume_pending") or int(active_scan.get("last_grid_ns",0)) < snapshot["stamp"]):
                        return
                    if (not all(finite(anchor.get(k)) for k in ("x","y","yaw","speed","yaw_rate")) or
                            abs(anchor["speed"]) > .02 or abs(anchor["yaw_rate"]) > .04 or
                            abs(pose["speed"]) > .02 or abs(pose["yaw_rate"]) > .04 or
                            math.dist(xy(anchor),xy(pose)) > .02 or abs(wrap_angle(anchor["yaw"]-pose["yaw"])) > .04):
                        floor["fault"] = "scan_resume_pose_discontinuity"
                    else:
                        floor.setdefault("pause_segments",[]).append({"before":anchor.get("stamp_ns"),
                            "after":snapshot["pose_header_ns"],"track_index":len(floor["track"])})
                        floor["pause_sequence"] = active_scan["pause_sequence"]
                        floor["last_pose_ns"] = snapshot["pose_header_ns"]
                        floor.pop("pause_stop_anchor",None)
                        self.save()
            if snapshot and not floor.get("fault") and ("last_grid_ns" in floor or snapshot["stamp"] > row["epoch_ns"]):
                try:
                    self._floor_accumulator = survey_floor.observe(row, snapshot, self._floor_accumulator)
                    self._floor_live = (row["id"], snapshot)
                except (ValueError, KeyError, TypeError) as error:
                    floor["fault"] = str(error)
                    self.save()
            if floor.get("fault"):
                if row["active"]:
                    return self.reconcile(row, "测绘坐标或代次失效，停车核对原操作", cancel=True)
                return self.finish(row, "BLOCKED", "BLOCKED", "测绘证据失效：" + floor["fault"])
        row["local_observation"] = snapshot.get("local_observation") if snapshot else None
        if snapshot:
            row["pose"], row["scan_m"] = snapshot["pose"], snapshot["scan_m"]
            if isinstance(snapshot.get("localization"), dict):
                row["localization"] = snapshot["localization"]
            t_mo = _active_t_map_odom(snapshot, row)
            pose_stamp = snapshot.get("pose_stamp_ns")
            speeds = row.setdefault("measured_speeds", [])
            if type(pose_stamp) is int and (not speeds or pose_stamp-speeds[-1][0] >= 200_000_000):
                speeds.append([pose_stamp, snapshot["pose"]["speed"]])
                del speeds[:-240]
            # Preserve start-to-finish measured positions with bounded adaptive downsampling.
            trail = row.setdefault("trajectory", [])
            position = xy(snapshot["pose"])
            step_dist = _append_bounded_trail(trail, position)
            if not t_mo.is_identity():
                map_trail = row.setdefault("map_trajectory", [])
                _append_bounded_trail(map_trail, [round(v, 4) for v in t_mo.apply_point(position)])
            if step_dist > 0.0:
                row["distance_traveled_m"] = round(float(row.get("distance_traveled_m", 0.0)) + step_dist, 3)
        if row.get("relocalization_receipt") and row.get("alignment_target") and not _alignment(snapshot,row):
            if row["active"]:
                return self.reconcile(row,"导航期间地图或定位来源改变，停车核对原操作",cancel=True)
            return self.finish(row,"BLOCKED","BLOCKED","导航期间地图或定位来源改变",map_ref=row.get("map_ref"))
        if row.get("geodetic_tracking"):
            basis = _tracking_scope(snapshot) if snapshot else None
            if basis!=row["geodetic_tracking"] or not _geodetic_transform(snapshot,basis,self.config.get("enu_origin"),"map"):
                if row["active"]:
                    return self.reconcile(row,"经纬度导航的定位来源失效，停车核对原操作",cancel=True)
                return self.finish(row,"BLOCKED","BLOCKED","经纬度导航的定位来源失效",map_ref=row.get("map_ref"))
        if row["active"]:
            if row["active"].get("public_scope") and not survey_floor.within_public_segment(row["active"]["public_scope"],snapshot):
                return self.reconcile(row,"公共空间通行凭证已过期或实测位置偏离已准入走廊",cancel=True)
            if not snapshot:
                self.reconcile(row, "观测失效，核对原动作并停车", cancel=True,
                               observation_issue=getattr(self.rover,"observation_issue",None))
            else:
                self.reconcile(row)
            return
        if row["status"] == "WAITING_OPERATOR":
            return
        if row.get("recovery"):
            if time.time() >= row["recovery"]["deadline"]:
                return self.recovery_blocked(row, row["recovery"], "复查期结束，通道仍未取得可通行证据")
            if snapshot:
                return self.stationary_review(row, snapshot)
            return
        if floor and row.get("scope_wait"):
            wait = row["scope_wait"]
            if time.time() >= wait["deadline"]:
                return self.finish(row,"BLOCKED","PUBLIC_SCOPE_UNAVAILABLE","公共区域判定等待超时，已保留扫描",
                                   scan_id=row.get("scan_id"),map_status="PARTIAL",scope_reason=wait["reason"])
            if snapshot:
                if math.dist(wait["origin"],xy(snapshot["pose"])) > .02:
                    return self.finish(row,"BLOCKED","PUBLIC_SCOPE_UNAVAILABLE","等待判定期间底盘位置改变",map_status="PARTIAL")
                if wait["mode"] == "completion":
                    return self.publish(row,snapshot)
                return self.start_leg(row,snapshot,wait["plan"],wait["mode"],wait.get("recovery"))
            return
        if time.time() - row["created"] - row.get("agent_hold_seconds", 0) > self.config["timeout_s"]:
            if floor and floor["track"] and snapshot:
                floor["return_blocked"] = "mission_time_budget"
                return self.publish(row, snapshot, reason="mission_time_budget")
            self.finish(row, "BLOCKED", "BLOCKED", "任务时间预算耗尽")
            return
        if snapshot is None:
            if not self.missing_since:
                self.missing_since = time.monotonic()
            if time.monotonic() - self.missing_since > 14:
                self.finish(row, "BLOCKED", "BLOCKED", "缺少同坐标系下的新鲜位姿、栅格或激光")
            return
        self.missing_since = 0.0
        if row["kind"] == "survey":
            if "epoch_ns" not in row:
                return self.admit_mapping(row, snapshot)
            if snapshot["stamp"] <= max(row["epoch_ns"], row.get("resume_after", 0)):
                return
            return self.map_step(row, snapshot)
        if row["kind"] == "relocalize":
            return self.reloc_only_step(row, snapshot)
        return self.nav_step(row, snapshot)

    def admit_mapping(self, row, snapshot):
        area = self.config["area"]
        strict = row.get("tool_version") in ("3","3.1")
        if strict:
            floor = survey_floor.admission(self.config, row, snapshot)
            active_scan = self.scans.current()
            if not active_scan:
                self.scan_command(dict(action="start", scan_id=row["id"], operation_id=row["operation_id"] + "/scan-start"))
                return
            if active_scan["state"] in ("STARTING","RESETTING","PAUSED"):
                return
            if active_scan["state"] != "OPEN" or not active_scan.get("last_grid_ns"):
                if active_scan["state"] == "FAULT":
                    raise ValueError("active_scan_faulted")
                return
            if (active_scan["frame"] != floor["frame"] or active_scan["map_source"] != floor["grid_publisher"] or
                    active_scan["pose_source"] != floor["pose_publisher"] or active_scan["epoch_ns"] != str(snapshot["map_epoch_ns"])):
                raise ValueError("active_scan_source_mismatch")
            row["scan_id"] = active_scan["scan_id"]
            self.scans.motion_status(row["scan_id"],None)
            floor["pause_sequence"] = active_scan.get("pause_sequence",0)
        elif normalize(row["target"]) not in {normalize(alias) for alias in area["aliases"]}:
            return self.finish(row, "BLOCKED", "BLOCKED", "该区域没有探索授权")
        if row.get("reset_prepared"):
            return self.finish(row, "RECOVERY_REQUIRED", "BLOCKED", "空图初始化结果未知，禁止重复清空")
        row["reset_prepared"] = True
        row["area"] = floor["policy"]["bounds"] if strict else area["bounds"]
        self.save()
        epoch = int(active_scan["epoch_ns"]) if strict else self.rover.begin()
        if strict:
            self._floor_accumulator = None
            floor["epoch_ns"] = epoch
            row["floor"] = floor
        snap_g = Grid(snapshot["grid"])
        clean_snap_grid = {k: v for k, v in snapshot["grid"].items() if k not in ("cells", "cells_b64", "shm_grid")}
        initial = {**clean_snap_grid, "cells_bin": b"\xff" * len(snap_g.cells)}
        total = self.coverage(initial, row["area"])["total"]
        row.update(phase="EMPTY_MAP", epoch_ns=epoch, grid=initial,
                   coverage={"known":0, "total":total, "unknown":total}, initial_pose=snapshot["pose"])
        self.event(row, "empty_map", "已开新建图会话，范围内栅格全部未知", known=0, total=total, ros_stamp_ns=epoch)
        self.next_tick = time.monotonic()+1.7

    @staticmethod
    def coverage(raw, bounds):
        grid = Grid(raw)
        x0,y0,x1,y1 = bounds
        values = [v for i,v in enumerate(grid.cells) if (p:=grid.center(i)) and x0 <= p[0] <= x1 and y0 <= p[1] <= y1]
        known = sum(v >= 0 for v in values)
        return {"known":known, "total":len(values), "unknown":len(values)-known}

    def update_semantic(self, row, snap, pose):
        for sampled in self.rover.observations:
            previous = row["observations"][-1] if row["observations"] else None
            sampled_pt = sampled.get("point")
            last_same = next(
                (
                    o for o in reversed(row["observations"])
                    if o.get("label") == sampled.get("label")
                    and (
                        not (
                            isinstance(sampled_pt, (list, tuple))
                            and len(sampled_pt) >= 2
                            and isinstance(o.get("point"), (list, tuple))
                            and len(o["point"]) >= 2
                        )
                        or math.dist(sampled_pt[:2], o["point"][:2]) <= 0.45
                    )
                ),
                None,
            )
            if (
                sampled["stamp_s"] * 1e9 <= row["epoch_ns"]
                or (
                    previous
                    and (
                        sampled["stamp_s"] < previous["stamp_s"]
                        or any(o.get("source_id") == sampled.get("source_id") and
                               o.get("evidence_ref") == sampled.get("evidence_ref") and
                               o.get("label") == sampled.get("label") and o.get("point") == sampled_pt
                               for o in row["observations"])
                    )
                )
                or (last_same and math.dist(sampled["pose"][:2], last_same["pose"][:2]) < 0.16)
            ):
                continue
            row["observations"] = [*row["observations"][-94:], sampled]
        if not row["observations"]:
            return
        if time.time()-row.get("semantic_checked",0) < 1.3:
            return
        row["semantic_checked"] = time.time()
        multi_instance = bool(self.config.get("multi_instance_semantics", True))
        sem_req = dict(
            grid=snap["grid"],
            map_id=row["id"],
            frame=snap["grid"]["frame"],
            observations=row["observations"],
            pose=pose,
            bounds=row["area"],
            footprint_radius=self.config["radius"],
            multi_instance=multi_instance,
        )
        cfg_zones = self.config.get("zones") or (self.config.get("scene_geometry") or {}).get("zones")
        if isinstance(cfg_zones, list) and cfg_zones:
            sem_req["zones"] = cfg_zones
        if isinstance(self.config.get("walk_graph"), dict):
            sem_req["walk_graph"] = self.config["walk_graph"]
        try:
            reply = self.service(row, SEMANTIC, sem_req)
        except (PluginUnavailable, OSError) as error:
            if not row.get("semantic_unavailable"):
                row["semantic_unavailable"] = True
                self.event(row,"semantic_unavailable","语义提供者暂不可用，继续建立通行图", reason=str(error)[:160])
            return
        row.pop("semantic_unavailable",None)
        if reply.get("status") != "ok" or reply.get("map_id") != row["id"] or reply.get("frame") != snap["grid"]["frame"]:
            raise ValueError("semantic_binding_mismatch")
        previous = {m["id"]:m["status"] for m in row["markers"]}
        row["candidates"] = reply["candidates"]
        if isinstance(reply.get("scene_graph"), dict):
            row["scene_graph"] = reply["scene_graph"]
        if isinstance(reply.get("rejected_dynamic"), list):
            row["rejected_dynamic"] = reply["rejected_dynamic"]
        row["markers"] = [
            dict(
                id=p["entity_id"],
                entity_id=p["entity_id"],
                label=p["name"],
                x=p["anchor"][0],
                y=p["anchor"][1],
                status=p["state"],
                entrance=p.get("entrance_pose"),
                **({k: p[k] for k in ("zone", "zone_label", "environment", "category", "ocr_text", "source_kind", "evidence_ref") if p.get(k) is not None}),
            )
            for p in row["candidates"]
        ]
        for mark in row["markers"]:
            if previous.get(mark["id"]) != mark["status"]:
                self.event(row, "semantic_confirmed" if mark["status"]=="confirmed" else "semantic_candidate",
                           ("多视角与入口通过核验：" if mark["status"]=="confirmed" else "发现候选门牌：")+mark["label"],
                           marker=mark, binding=row["bindings"][SEMANTIC]["binding"])

    def map_step(self, row, snap):
        raw, pose = snap["grid"], xy(snap["pose"])
        floor = row.get("floor")
        if floor:
            raw = row["grid"]
            if floor.get("return_reason"):
                return self.publish(row, snap)
        row["grid"] = raw
        row["coverage"] = survey_floor.coverage(raw, floor["policy"]) if floor else self.coverage(raw, row["area"])
        if floor and time.time()-row["created"] >= self.config["timeout_s"] * .8:
            return self.publish(row, snap, reason="outbound_time_budget")
        self.update_semantic(row,snap,pose)
        if row["phase"] == "EMPTY_MAP":
            row["phase"] = "EXPLORING"
            self.event(row, "observed", "收到首批新鲜激光和位姿，开始选择可达前沿",
                       **row["coverage"], ros_stamp_ns=snap["stamp"])
        if row.get("publish_input"):
            return self.publish(row, snap)
        public = row.get("tool_version") == "3.1" and floor and floor["policy"].get("scope") == "reachable_public_area"
        if public:
            if row["sequence"] >= self.config["max_goals"]:
                return self.publish(row,snap,reason="goal_budget")
            proof, raw = survey_floor.public_frontiers(raw,floor,pose)
            floor["public_frontiers"] = proof
            if proof["exhausted"] and not row["avoid"] and not row.get("blocked_goals"):
                return self.publish(row,snap,reason="public_frontiers_exhausted")
        elif row["coverage"]["unknown"] == 0:
            return self.publish(row, snap)
        explore_radius = self.config["radius"] + float(self.config.get("clearance_margin_m", 0.0) or 0.0)
        args = dict(grid=raw, pose=pose, bounds=row["area"], footprint_radius=explore_radius,
                    clearance_margin_m=0.0,
                    min_step=.17, max_step=self.config["max_step"], visited=row["visited"], avoid=row["avoid"])
        if public:
            args["observed_window"] = True
        if row["anomaly"]:
            return self.review(row, snap, args)
        excluded = [dict(center=p,radius=.13) for p in row.get("blocked_goals",[])
                    if math.dist(p,pose) >= self.config["radius"]+.25]
        args["avoid"] = [*row["avoid"], *excluded, *(floor["policy"]["keepouts"] if floor else [])]
        exhausted = row["sequence"] >= self.config["max_goals"]
        if floor and exhausted:
            return self.publish(row, snap, reason="goal_budget")
        plan = ({"state":"PARTIAL","reason":"goal_budget"} if exhausted else self.service(row, FRONTIER, args))
        row["retries"] = 0
        if plan["state"] == "WAYPOINT" and row["stagnant"] < 3:
            return self.start_leg(row, snap, plan, "frontier")
        if public:
            return self.publish(row,snap,reason="unresolved_public_frontier")
        if plan["state"] == "COMPLETE":
            return self.publish(row, snap)
        if len(row["history"]) >= self.config.get("max_interventions", 1):
            return self.publish(row, snap)
        pending = next((p for p in row["candidates"] if p["state"]=="proposed" and p["reason"]=="need_alternate_view"
                        and all(math.dist(p["anchor"],a["center"]) > a["radius"] for a in row["avoid"])), None)
        point = pending["anchor"] if pending else unknown_point(raw,row["area"],pose,row["avoid"])
        if point is None or row["avoid"] and not pending and plan["state"] != "WAYPOINT":
            return self.publish(row, snap)
        row["phase"] = "RESCAN"
        row["anomaly"] = dict(id=f"review-{len(row['history'])+1}",status="reviewing",reason=(
            "候选门牌缺少不同视角" if pending else "前沿不可达或连续观测没有增加覆盖"),xy=point,
            attempts=0, viewpoints=[], area_kind="semantic" if pending else "coverage",
            initial_known=row["coverage"]["known"], label=pending["name"] if pending else None, actions=[])
        self.event(row, "anomaly", "检测到需复查区域，先尝试换视角", xy=point, reason=plan["reason"])
        self.next_tick = time.monotonic()+.7

    def review(self, row, snap, args):
        anomaly = row["anomaly"]
        snap_g = Grid(snap["grid"])
        anom_idx = snap_g.index(anomaly["xy"])
        resolved = (anomaly["area_kind"] == "coverage" and
                    row["coverage"]["known"] > anomaly["initial_known"] and
                    anom_idx >= 0 and
                    snap_g.cells[anom_idx] >= 0)
        if anomaly["area_kind"] == "semantic":
            resolved = any(p["state"]=="confirmed" and p["name"]==anomaly["label"] for p in row["candidates"])
        if resolved:
            row.update(anomaly=None, stagnant=0, phase="EXPLORING")
            self.event(row, "anomaly_resolved", "新的观测已解开该区域的疑问", xy=anomaly["xy"])
            return
        if anomaly["attempts"] < self.config["max_refocus"]:
            plan = self.service(row, FRONTIER, {**args, "mode":"refocus",
                    "review":{"point":anomaly["xy"],"viewpoints":anomaly["viewpoints"]}})
            anomaly["attempts"] += 1
            if plan["state"] == "WAYPOINT":
                anomaly["viewpoints"].extend((args["pose"],plan["goal"]))
                return self.start_leg(row, snap, plan, "refocus")
            self.event(row, "refocus_unavailable", "占用栅格找不到安全的替代观察点", xy=anomaly["xy"],
                       reason=plan["reason"])
        if abs(snap["pose"]["speed"]) > .025 or abs(snap["pose"]["yaw_rate"]) > .05:
            return
        if any(item["id"] == anomaly["id"] for item in row["history"]):
            anomaly["id"] = f"review-{len(row['history'])+1}"
        if self.config.get("autonomous_skip_unreachable") is True and anomaly.get("area_kind") == "coverage":
            row["history"].append({"id": anomaly["id"], "decision": "skip", "xy": anomaly["xy"], "autonomous": True})
            row["avoid"].append({"center": anomaly["xy"], "radius": .33})
            row["anomaly"] = None
            row.update(status="RUNNING", phase="RESUMED", stagnant=0, resume_after=snap["stamp"])
            self.event(row, "resumed", "自动补扫确认该处为墙体或不可达遮挡，自动标记待复核并继续建图",
                       decision="skip", anomaly_id=anomaly["id"], autonomous=True,
                       operation_id=row["operation_id"], xy=anomaly["xy"])
            return
        anomaly.update(status="waiting",actions=[{"id":"skip","label":"标记待复核并继续"},{"id":"retry","label":"允许再补扫"}])
        row.update(status="WAITING_OPERATOR", phase="WAITING_OPERATOR", path=[], route_curve=None, frontier=None)
        self.event(row, "intervention_requested", "自动补扫仍无法确认，等待区域处理决定",
                   xy=anomaly["xy"], attempts=anomaly["attempts"], anomaly_id=anomaly["id"])

    def return_to_floor_start(self, row, snap):
        floor = row["floor"]
        if floor.get("return_blocked"):
            return True
        home, here = floor["track"][0][1:], xy(snap["pose"])
        if math.dist(home, here) <= .12:
            proof = survey_floor.stop_receipt(floor, self.rover.pose_samples, snap["pose_header_ns"])
            if proof:
                floor["stop"] = proof
                return True
            return False
        if floor.get("return_attempts", 0) >= self.config["max_goals"] + 1:
            floor["return_blocked"] = "return_budget"
            return True
        route_grid = row["grid"]
        if row.get("tool_version") == "3.1" and floor.get("room_boundaries"):
            _, route_grid = survey_floor.public_frontiers(route_grid,floor,here)
        plan = self.service(row, ROUTE, dict(published_grid=route_grid, live_grid=snap["grid"], pose=here,
                            goal=home, bounds=row["area"], footprint_radius=self.config["radius"],
                            max_step=self.config["max_step"], avoid=[*row["avoid"], *floor["policy"]["keepouts"]],
                            execution_mode="continuous_path", observed_prefix=True, allow_live_window=True))
        if plan.get("state") != "WAYPOINT":
            floor["return_blocked"] = plan.get("reason", "return_route_unavailable")
            return True
        self.start_leg(row, snap, plan, "return")
        return False

    def publish(self, row, snap, reason=None):
        if row.get("floor"):
            row["coverage"] = survey_floor.coverage(row["grid"], row["floor"]["policy"])
        if row["coverage"]["known"] <= 0:
            return self.finish(row, "BLOCKED", "BLOCKED", "地图没有有效观测")
        floor = row.get("floor")
        if floor and not row.get("publish_input"):
            if "return_reason" not in floor:
                floor.update(return_reason=reason or ("reachable_area_observed" if row["coverage"]["unknown"] == 0
                                                       else "unresolved_coverage"),
                             return_start_ns=snap["pose_header_ns"])
                self.event(row, "return_started", "已冻结本次探索进度，按实际起点返航", reason=floor["return_reason"])
            if not self.return_to_floor_start(row, snap):
                return
            floor["route"] = survey_floor.loop_evidence(floor, row["grid"], xy(snap["pose"]))
        margin = float(self.config.get("clearance_margin_m", 0.0) or 0.0)
        if (
            not floor and margin > 0.0
            and not row.get("publish_input")
            and not row.get("returned_to_staging")
            and row.get("return_legs", 0) < 6
            and isinstance(row.get("initial_pose"), dict)
        ):
            pose_xy = xy(snap["pose"])
            home_xy = [float(row["initial_pose"]["x"]), float(row["initial_pose"]["y"])]
            live_g = Grid(snap["grid"])
            p_idx = live_g.index(pose_xy)
            staging_clear = p_idx >= 0 and clearance_mask(live_g, self.config["radius"] + margin)[0][p_idx]
            if not staging_clear and math.dist(pose_xy, home_xy) > 0.25:
                try:
                    ret_plan = self.service(row, ROUTE, dict(
                        published_grid=row["grid"], live_grid=snap["grid"], pose=pose_xy,
                        goal=home_xy, bounds=row["area"], footprint_radius=self.config["radius"],
                        clearance_margin_m=0.0, max_step=self.config["max_step"],
                        avoid=row["avoid"], execution_mode="waypoint", rejected=[],
                    ))
                    if ret_plan.get("state") == "WAYPOINT":
                        row["return_legs"] = row.get("return_legs", 0) + 1
                        return self.start_leg(row, snap, ret_plan, "frontier")
                except (OSError, ValueError, KeyError, PluginUnavailable):
                    pass
            row["returned_to_staging"] = True
        outcome = "PARTIAL" if row["coverage"]["unknown"] or row["avoid"] else "COMPLETE"
        if floor and row.get("tool_version") == "3.1" and floor["policy"].get("scope") == "reachable_public_area":
            frontier, _ = survey_floor.public_frontiers(row["grid"],floor,xy(snap["pose"]))
            floor["public_frontiers"] = frontier
            outcome = "PARTIAL"
            if (floor["return_reason"] == "public_frontiers_exhausted" and frontier["exhausted"]
                    and not floor.get("return_blocked") and not row["avoid"] and not row.get("blocked_goals")
                    and floor.get("stop") and floor["route"]["loop_observed"]):
                try:
                    self.verify_scope_health(row)
                except (OSError,ValueError,KeyError,PluginUnavailable) as error:
                    return self.wait_for_scope(row,snap,{},"completion",str(error))
                row.pop("scope_wait",None)
                outcome = "COMPLETE"
        elif floor and (floor["return_reason"] != "reachable_area_observed" or
                      not floor.get("stop") or not floor["route"]["loop_observed"]):
            outcome = "PARTIAL"
        publication = row.get("publish_input")
        if publication is None:
            publication = dict(map_id=row["id"], grid=row["grid"], operation_id=row["operation_id"],
                               robot_id=floor["robot_id"] if floor else self.config["robot_id"],
                               calibration_id=floor["calibration_id"] if floor else self.config["calibration_id"],
                               stamp_ns=snap["stamp"], state=outcome, reason=floor["return_reason"] if floor else "coverage_budget",
                               semantic=row["candidates"], avoid=[*row["avoid"], *(floor["policy"]["keepouts"] if floor else [])])
            if isinstance(row.get("scene_graph"), dict):
                publication["scene_graph"] = row["scene_graph"]
            if floor:
                publication["survey_provenance"] = dict(frame=floor["frame"], epoch_ns=floor["epoch_ns"],
                    source_node=floor["policy"]["source_node"], map_source=floor["grid_publisher"],
                    pose_source=floor["pose_publisher"], start=floor["track"][0], farthest=floor["farthest"],
                    end=[snap["pose_header_ns"], *xy(snap["pose"])], track_sha256=floor["route"]["track_sha256"])
                row["pending_navigation_map"] = {k:v for k,v in publication.items() if k != "grid"}
                result = "SUCCEEDED" if outcome=="COMPLETE" else "BLOCKED"
                phase = "MOTION_COMPLETE" if outcome=="COMPLETE" else "PARTIAL_SURVEY"
                reason = ("已完成环行并在实测起点停稳" if outcome=="COMPLETE" else "探索或返航证据不足")
                if floor.get("stop"):
                    self.scans.motion_status(row["scan_id"],dict(task_id=row["task_id"],state="returned_stopped",
                        stamp_ns=str(floor["stop"]["last_stamp_ns"]), xy=xy(snap["pose"]),error_m=floor["stop"]["error_m"]))
                return self.finish(row,result,phase,reason+"，扫描会话仍由用户控制",
                    scan_id=row["scan_id"], coverage=row["coverage"], map_status=outcome,
                    frame=floor["frame"], epoch_ns=floor["epoch_ns"], initial_pose=row["initial_pose"],
                    final_pose=snap["pose"], route=floor["route"],stop=floor.get("stop"),
                    public_frontiers=floor.get("public_frontiers"),room_boundaries=floor.get("room_boundaries",[]),
                    return_reason=floor.get("return_blocked") or floor["return_reason"], markers=row["markers"])
            row.update(publish_input=publication, phase="PUBLISHING")
            self.event(row, "publishing", "冻结栅格、语义与配准证据", coverage=row["coverage"], state=outcome)
        reply = self.service(row, PUBLISH, publication)
        ref = reply["map_ref"]
        if reply.get("status")!="ok" or ref["frame"]!=publication["grid"]["frame"] or ref["id"] != row["id"]:
            raise ValueError("publication_binding_mismatch")
        for prior in self.rows.values():
            prior.pop("promoted_navigation_map", None)
        row.update(map_ref=ref, grid=publication["grid"], promoted_navigation_map=True)
        row["coverage"] = self.coverage(publication["grid"],row["area"])
        self.finish(row, "SUCCEEDED", "MAP_PUBLISHED", "已发布"+("部分地图，待复核区域仍保留" if outcome=="PARTIAL" else "探索地图"),
                    map_ref=ref, calibration_id=publication["calibration_id"],
                    coverage=row["coverage"], map_status=outcome, markers=row["markers"],
                    initial_pose=row["initial_pose"], final_pose=snap["pose"], deferred=row["history"], bindings=row["bindings"])

    def publish_sealed_window(self, row):
        scan_id = row["scan_id"]
        meta = self.scans.metadata(scan_id)
        if meta["state"] != "SEALED":
            return False
        try:
            grid, scan_ref = self.scans.navigation_window(scan_id,row["grid"])
            payload = dict(row["pending_navigation_map"], grid=grid, source_scan_ref=scan_ref)
            ref = self.service(row,PUBLISH,payload)["map_ref"]
            loaded = self.service(row,LOAD,dict(map_id=ref["id"],revision=ref["revision"]))
            metadata = loaded["manifest"]["metadata"]
            if (loaded.get("status") != "ok" or loaded.get("map_ref") != ref or loaded.get("grid") != grid or
                    metadata.get("survey_provenance") != payload["survey_provenance"] or metadata.get("source_scan_ref") != scan_ref):
                raise ValueError("sealed_scan_navigation_readback_mismatch")
            if row["evidence"]["map_status"] == "COMPLETE":
                for other in self.rows.values():
                    other.pop("promoted_navigation_map",None)
                row["promoted_navigation_map"] = True
            row.update(map_ref=ref, grid=grid, scan_ref=scan_ref)
            row.pop("map_publication_error",None)
            self.event(row,"navigation_map_published","已从用户封存的扫描读回导航区域",map_ref=ref,scan_ref=scan_ref)
        except (ValueError,KeyError,TypeError,OSError,PluginUnavailable) as error:
            row["map_publication_error"] = str(error)[:180]
            self.save()
        return True

    def _active_map_source(self, row):
        if row.get("map_ref"):
            return [r for r in self.rows.values() if r.get("kind") in ("survey","map_import")
                    and r.get("status")=="SUCCEEDED" and r.get("map_ref")==row["map_ref"]]
        promoted = [r for r in self.rows.values()
                    if r.get("kind") in ("survey", "map_import") and r.get("status") == "SUCCEEDED"
                    and r.get("map_ref") and r.get("promoted_navigation_map") is True]
        if len(promoted) == 1 and (row.get("map_ref") is None or row["map_ref"]["id"] == promoted[0]["map_ref"]["id"]):
            return promoted
        active_id = self.config.get("navigation_map_id")
        return [r for r in self.rows.values() if r["kind"] in ("survey", "map_import")
                and r["status"] == "SUCCEEDED" and r.get("map_ref")
                and (active_id is None or r["map_ref"]["id"] == active_id)]

    def _bound_map_issue(self, row, *, check_marker=False):
        binding = row.get("entity_binding")
        if not binding:
            return None
        sources = self._active_map_source({})
        if row["target"] not in (binding["label"], _bound_query(binding)):
            return "entity_binding_mismatch"
        if len(sources) != 1:
            return "map_revision_changed"
        ref = sources[0]["map_ref"]
        if (ref["id"], ref["revision"]) != (binding["map_id"], binding["map_revision"]):
            return "map_revision_changed"
        if check_marker:
            published = self.service(row, LOAD, {"map_id": ref["id"], "revision": ref["revision"]})
            if published.get("map_ref") != ref or not _selected_marker(binding, published):
                return "entity_binding_mismatch"
        return None

    def _dispatch_reloc_bootstrap_leg(self, row, snap, boot_plan):
        if not self._agent_motion_permitted(row):
            return
        if issue := self._bound_map_issue(row):
            return self.finish(row, "BLOCKED", "BLOCKED", "点选的地图修订已变更", code=issue)
        goal = boot_plan["goal_odom_xy"]
        origin = xy(snap["pose"])
        row["sequence"] += 1
        op = f"{row['id']}/reloc/{row['sequence']}"
        row["motion_operation_id"] = op
        row.pop("stop_witness", None)
        row.update(
            phase="RELOCALIZING",
            frontier=goal,
            path=[origin, goal],
            route_curve=None,
            active=dict(
                id=op,
                goal=goal,
                mode="reloc",
                estimated=0,
                continuous=False,
                tracking_target=goal,
                start_pose=origin,
                started=time.time(),
            ),
        )
        self.event(
            row,
            "relocalization_bootstrap",
            "外场空旷无特征区：沿实时净空扇区执行安全短基线微动以锁定 GPS 全局航向",
            operation_id=op,
            goal_odom_xy=goal,
            relative_heading_deg=boot_plan["relative_heading_deg"],
            sector_clearance_m=boot_plan["sector_clearance_m"],
            bootstrap_distance_m=boot_plan["bootstrap_distance_m"],
        )
        reply = self.rover.dispatch(op, goal)
        if not reply.accepted:
            row.update(active=None, stagnant=row["stagnant"] + 1)
            self.event(row, "motion_rejected", "机体拒绝重定位微动指令", operation_id=op, reason=reply.detail)
            self.next_tick = time.monotonic() + 1.0

    def _ensure_global_relocalized(self, row, snap, source):
        loc = snap.get("localization") if isinstance(snap, dict) else None
        manifest = source.get("evidence") or {}
        meta = manifest.get("metadata") or manifest
        ref = source["map_ref"]
        target = dict(ref={k:ref.get(k) for k in ("id","revision","frame")},
                      enu_origin=meta.get("enu_origin") or source.get("enu_origin"))
        if row.get("alignment_target",target)!=target:
            self.finish(row,"BLOCKED","BLOCKED","已绑定地图的修订或地理原点改变",map_ref=ref)
            return "blocked"
        row["alignment_target"] = target
        alignment = _alignment(snap,row)
        if alignment:
            t_mo, accepted = alignment
            pose_map = t_mo.apply_pose(snap["pose"])
            if not row.get("relocalization_receipt"):
                elapsed_s = round(max(0.0, time.time() - float(row.get("reloc_started_at") or row["created"])), 2)
                method = str(
                    accepted.get("reloc_method") or accepted.get("mode")
                    or "GLOBAL_ALIGNED"
                )
                receipt = {
                    "aligned": True,
                    "method": method,
                    "t_map_odom": t_mo.to_list(),
                    "map_pose": {
                        "x": round(pose_map["x"], 4),
                        "y": round(pose_map["y"], 4),
                        "yaw": round(pose_map.get("yaw", 0.0), 5),
                    },
                    "bootstrap_distance_m": round(float(row.get("reloc_distance_m", 0.0)), 3),
                    "reloc_steps": int(row.get("reloc_steps", 0)),
                    "elapsed_s": elapsed_s,
                    "pos_std_m": accepted["pos_std_m"] if finite(accepted.get("pos_std_m")) and accepted["pos_std_m"]>=0 else None,
                    "yaw_std_deg": accepted["yaw_std_deg"] if finite(accepted.get("yaw_std_deg")) and accepted["yaw_std_deg"]>=0 else None,
                    "map_ref":target["ref"],"tracking":_tracking_scope(snap),
                    "localization_source_gid":accepted.get("localization_source_gid"),
                }
                row["relocalization_receipt"] = receipt
                self.event(
                    row,
                    "relocalization_verified",
                    f"已完成全局重定位（{method}，位移 {receipt['bootstrap_distance_m']:.2f} m，耗时 {elapsed_s:.2f} s）",
                    **receipt,
                )
            return "aligned"

        if not _tracking_scope(snap) or (loc or {}).get("aligned") is True:
            self.finish(row,"BLOCKED","BLOCKED","无法核验所选地图、坐标变换与底盘定位代次",map_ref=ref)
            return "blocked"

        if self.config.get("auto_relocalize_on_boot") is False:
            mode_label = (loc or {}).get("mode", "UNALIGNED")
            reason = f"全局定位尚未完成对齐（当前状态：{mode_label}），单天线 RTK 需在开阔区行驶 ≥0.9m 锁定航向或加载室内先验重定位"
            row["diagnosis_override"] = {
                "severity": "warning",
                "boundary_kind": "localization_unaligned",
                "title": "任务边界上报：全局 map↔odom 定位尚未收敛（零误动作拦截）",
                "summary": reason,
                "suggestions": [
                    "未向底盘下发任何运动指令；若在室外，请确认 /rtk/gngga 进入有效解或开启 EDGE_AUTO_RELOCALIZE=1",
                    "若在室内无 GPS 门厅启动，请加载 FAST-LIVO2 室内结构锚点执行重定位",
                ],
                "candidate_commands": [],
            }
            self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=source["map_ref"])
            return "blocked"

        row.setdefault("reloc_started_at", time.time())
        row["phase"] = "RELOCALIZING"

        # 1. Try 0-motion Structural Scan-to-FAST-LIVO2-Map Relocalization (Outdoor GPS-seeded OR Indoor NO_FIX!)
        raw_scan = (
            snap.get("raw_scan")
            or (self.rover.latest_raw_scan() if hasattr(self.rover, "latest_raw_scan") else None)
        )
        if isinstance(raw_scan, dict) and isinstance(raw_scan.get("ranges"), list):
            cache_store = getattr(self, "_reloc_matchers", None)
            if cache_store is None:
                cache_store = self._reloc_matchers = {}
            cache_key = f"{source['map_ref']['id']}@{source['map_ref']['revision']}"
            matcher = cache_store.get(cache_key)
            if matcher is None:
                reloc_grid = source.get("indoor_reloc_grid")
                anchors = list(source.get("indoor_reloc_anchors") or [])
                if reloc_grid is None:
                    try:
                        loaded_reloc = self.service(row, LOAD, {
                            "map_id": source["map_ref"]["id"],
                            "revision": source["map_ref"]["revision"],
                            "include_reloc_anchors": True,
                            "binary_grid": True,
                        })
                        reloc_grid = loaded_reloc.get("indoor_reloc_grid") or loaded_reloc.get("grid")
                        anchors = list(loaded_reloc.get("indoor_reloc_anchors") or anchors)
                    except (OSError, ValueError, KeyError, PluginUnavailable):
                        reloc_grid = source.get("grid")
                if not anchors:
                    for m in (source.get("markers") or []):
                        if isinstance(m, dict) and m.get("environment") == "indoor":
                            ent = m.get("entrance") or [m.get("x", 0.0), m.get("y", 0.0)]
                            if len(ent) >= 2 and all(finite(v) for v in ent[:2]):
                                anchors.append([float(ent[0]), float(ent[1])])
                if isinstance(reloc_grid, dict):
                    try:
                        reloc_cells = grid_cells_view(reloc_grid)
                    except ValueError:
                        reloc_cells = ()
                    if any(c > 49 for c in reloc_cells):
                        matcher = StructuralScanMatcher(reloc_grid, indoor_anchors=anchors or None)
                        cache_store[cache_key] = matcher

            if matcher is not None:
                pts_base = scan_ranges_to_base_points(
                    raw_scan["ranges"],
                    angle_min=float(raw_scan.get("angle_min", -math.pi)),
                    angle_increment=float(raw_scan.get("angle_increment", 2.0 * math.pi / max(1, len(raw_scan["ranges"])))),
                )
                rtk_info = (loc or {}).get("rtk") or {}
                enu_seed = rtk_info.get("enu_xy")
                match_res = None
                method_tag = "INDOOR_LIVO_MAP_LOCK"
                if isinstance(enu_seed, list) and len(enu_seed) == 2 and (rtk_info.get("admitted_coarse") or rtk_info.get("admitted_tight")):
                    rad_m = max(1.2, min(3.5, 2.5 * float(rtk_info.get("pos_std_m", 0.3)) + 0.35))
                    match_res = matcher.match(pts_base, centers_xy=[(float(enu_seed[0]), float(enu_seed[1]))], search_radius_m=rad_m)
                    method_tag = "GNSS_SEEDED_LIVO_SCAN_LOCK"
                elif matcher.indoor_anchors:
                    match_res = matcher.match(pts_base, centers_xy=matcher.indoor_anchors, search_radius_m=3.2, min_inlier_ratio=0.58, min_peak_ratio=1.30)
                    method_tag = "INDOOR_LIVO_MAP_LOCK"

                if match_res is not None and match_res.admitted:
                    p = snap["pose"]
                    tf_yaw = wrap_angle(match_res.map_yaw - float(p["yaw"]))
                    c, s = math.cos(tf_yaw), math.sin(tf_yaw)
                    tx = match_res.map_x - (c * float(p["x"]) - s * float(p["y"]))
                    ty = match_res.map_y - (s * float(p["x"]) + c * float(p["y"]))
                    tf = SE2Transform(tx, ty, tf_yaw)
                    row["local_t_map_odom_override"] = tf.to_list()
                    row["local_reloc_identity"] = {"tracking":_tracking_scope(snap),"target":deepcopy(target)}
                    row["local_reloc_method"] = method_tag
                    row["local_pos_std_m"] = match_res.pos_std_m
                    row["local_yaw_std_deg"] = round(math.degrees(match_res.yaw_std_rad), 3)
                    return self._ensure_global_relocalized(row, snap, source)

        # 2. Outdoor Barren Open Field -> Active Short-Baseline GNSS Yaw Bootstrap via edge_core!
        rtk = (loc or {}).get("rtk") or {}
        has_gnss = bool(
            rtk.get("admitted_coarse")
            or rtk.get("admitted_tight")
            or rtk.get("fix_quality") in (2, 4, 5)
        )
        if has_gnss:
            if int(row.get("reloc_steps", 0)) >= 2:
                reason = "已完成 2 次外场短基线探测但 GPS 与里程计轨迹配准仍未收敛，已安全驻停请求检查天线或差分信号"
                row["diagnosis_override"] = {
                    "severity": "warning",
                    "boundary_kind": "relocalization_convergence_failed",
                    "title": "任务边界上报：外场 GPS+SLAM 轨迹重定位残差超限",
                    "summary": reason,
                    "suggestions": [
                        "检查 /rtk/gngga 差分龄期与卫星遮挡，确认底盘轮速/FAST-LIVO2 里程计输出正常",
                    ],
                    "candidate_commands": [],
                }
                self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=source["map_ref"])
                return "blocked"

            scan_ranges = raw_scan.get("ranges") if isinstance(raw_scan, dict) else None
            ang_min = float(raw_scan.get("angle_min", -math.pi)) if isinstance(raw_scan, dict) else -math.pi
            ang_inc = float(raw_scan["angle_increment"]) if isinstance(raw_scan, dict) and "angle_increment" in raw_scan else None
            boot_dist = float(self.config.get("reloc_bootstrap_dist_m", 1.05))
            boot_plan = plan_relocalization_bootstrap_vector(
                odom_x=float(snap["pose"]["x"]),
                odom_y=float(snap["pose"]["y"]),
                odom_yaw=float(snap["pose"].get("yaw", 0.0)),
                scan_ranges=scan_ranges,
                angle_min=ang_min,
                angle_increment=ang_inc,
                grid_dict=snap["grid"],
                footprint_radius_m=float(self.config.get("radius", 0.30)),
                bootstrap_dist_m=boot_dist,
            )
            if boot_plan is None:
                reason = "冷启动重定位需要 ~1.0m 短基线微动锁定单天线 GPS 航向，但四周实时障碍净空不足，执行零误动作拦截"
                row["diagnosis_override"] = {
                    "severity": "warning",
                    "boundary_kind": "relocalization_clearance_insufficient",
                    "title": "任务边界上报：重定位微动四周净空不足（零误动作拦截）",
                    "summary": reason,
                    "suggestions": [
                        "未向底盘下发任何运动指令；请移除紧贴车体的近距障碍或遥控移至 ≥1.8m 净空区后重试",
                    ],
                    "candidate_commands": [],
                }
                self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=source["map_ref"])
                return "blocked"

            self._dispatch_reloc_bootstrap_leg(row, snap, boot_plan)
            return "waiting"

        # 3. Neither GNSS fix nor indoor structural scan match available
        row["reloc_no_fix_ticks"] = int(row.get("reloc_no_fix_ticks", 0)) + 1
        wait_elapsed = time.time() - float(row.get("reloc_started_at") or row["created"])
        if row["reloc_no_fix_ticks"] >= 3 or wait_elapsed >= 2.5:
            reason = "冷启动重定位受阻：当前无有效 GPS 信号（NO_FIX）且局部扫描未匹配到室内先验结构锚点，执行零误动作拦截"
            row["diagnosis_override"] = {
                "severity": "warning",
                "boundary_kind": "gnss_signal_unavailable",
                "title": "任务边界上报：无有效 GPS 信号且缺少室内结构特征（零误动作拦截）",
                "summary": reason,
                "suggestions": [
                    "未向底盘下发任何速度指令；若在外场，请检查 RTK 天线与 NTRIP 差分链路直至 fix_quality 进入 4/5/2",
                    "若在室内，请确认机器人位于已采集 FAST-LIVO2 高精地图的室内门厅/走廊锚点范围内",
                ],
                "candidate_commands": [],
            }
            self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=source["map_ref"])
            return "blocked"
        return "waiting"

    def reloc_only_step(self, row, snap):
        sources = self._active_map_source(row)
        if len(sources) != 1:
            return self.finish(row, "BLOCKED", "BLOCKED", "未找到唯一的已发布高精地图以执行开机重定位")
        source, = sources
        row["map_ref"] = source["map_ref"]
        state = self._ensure_global_relocalized(row, snap, source)
        if state != "aligned":
            return
        if abs(snap["pose"]["speed"]) > 0.025 or abs(snap["pose"]["yaw_rate"]) > 0.05:
            return
        receipt = row["relocalization_receipt"]
        self.finish(
            row,
            "SUCCEEDED",
            "RELOCALIZED",
            f"开机自动重定位已完成（模式：{receipt['method']}，全局位姿 ({receipt['map_pose']['x']:.2f}, {receipt['map_pose']['y']:.2f}) m）",
            map_ref=source["map_ref"],
            relocalization=receipt,
            observed_xy=[receipt["map_pose"]["x"], receipt["map_pose"]["y"]],
            t_map_odom=receipt["t_map_odom"],
        )

    def _refresh_active_leg_transform(self, row, snap):
        """Re-project active map goal & subgrid into continuous `odom` whenever GPS updates `T_map_odom` mid-leg."""
        if not isinstance(row.get("active_map_goal"), list) or row.get("mapless_live"):
            return
        t_mo = _active_t_map_odom(snap, row)
        if not _is_global_aligned(snap, row) and t_mo.is_identity():
            return
        prev_raw = row.get("last_t_map_odom")
        prev_tf = SE2Transform.from_list(prev_raw) if isinstance(prev_raw, list) else SE2Transform()
        shift_m = math.hypot(t_mo.tx - prev_tf.tx, t_mo.ty - prev_tf.ty)
        shift_yaw = abs(wrap_angle(t_mo.yaw - prev_tf.yaw))
        if prev_raw is not None and shift_m < 0.030 and shift_yaw < math.radians(0.45):
            return
        t_om = t_mo.inverse()
        new_goal_odom = [round(v, 4) for v in t_om.apply_point(row["active_map_goal"])]
        row["goal"] = new_goal_odom
        if isinstance(row.get("map_area"), list):
            pad_m = 25.0 if row.get("corridor_graph_mode") else (1.0 if not t_mo.is_identity() else 0.0)
            row["area"] = _odom_exec_area(row["map_area"], t_mo, pad=pad_m)
        raw_sub = row.get("raw_map_subgrid")
        if isinstance(raw_sub, dict):
            projected = {
                **raw_sub,
                "frame": snap["grid"]["frame"],
                "origin": t_om.transform_grid_origin(raw_sub["origin"]),
            }
            row["loaded"] = projected
            row["grid"] = projected
        row["last_t_map_odom"] = t_mo.to_list()
        if row.get("terminal_verified") and math.dist(xy(snap["pose"]), new_goal_odom) > 0.085:
            row.pop("terminal_verified", None)

    def _activate_next_corridor_leg(self, row, snap):
        queue = row.get("relay_queue") or []
        if not queue:
            return False
        leg = queue[0]
        deferred_tail_leg = None
        t_mo = _active_t_map_odom(snap, row)
        t_om = t_mo.inverse()
        pose_odom_xy = xy(snap["pose"])
        pose_map_xy = t_mo.apply_point(pose_odom_xy) if not t_mo.is_identity() else pose_odom_xy
        map_goal_xy = list(leg.get("map_goal") or leg["goal"])
        goal_xy = list(map_goal_xy)
        sub_grid = None
        sub_layers = None
        raw_map_subgrid = None
        if row.get("corridor_graph_mode"):
            guide_pts = [
                pose_map_xy,
                *(pt for pt, _ in (leg.get("corridor_waypoints") or ())),
                map_goal_xy,
            ]
            cbounds = _corridor_box_points(guide_pts, row["map_area"], pad=4.2)
            ref = row["map_ref"]
            loc_id = row.get("locomotion_profile") or self.config.get("locomotion_profile", "lingao_wheeled")
            loaded_reply = self.service(row, LOAD, {
                "map_id": ref["id"],
                "revision": ref["revision"],
                "corridor_bounds": cbounds,
                "locomotion_profile": loc_id,
                "binary_grid": True,
            })
            if loaded_reply.get("status") != "ok" or loaded_reply.get("map_ref") != ref:
                raise ValueError("map_load_binding_mismatch")
            sub_grid = loaded_reply.get("corridor_grid") or loaded_reply.get("grid")
            sub_layers = loaded_reply.get("corridor_semantic_layers") or loaded_reply.get("semantic_layers")
            if isinstance(sub_grid, dict):
                g_obj = Grid(sub_grid)
                c_wps = leg.get("corridor_waypoints") or []
                if len(c_wps) > 1 and g_obj.index(map_goal_xy) < 0:
                    # Provider returned a smaller corridor subgrid than requested; fall back
                    # cleanly to the farthest topological waypoint contained in sub_grid.
                    farthest = None
                    for idx_wp, (wp_pt, _) in enumerate(c_wps):
                        if g_obj.index(wp_pt) >= 0:
                            farthest = idx_wp
                    if farthest is not None and farthest < len(c_wps) - 1:
                        tail_wps = list(c_wps[farthest + 1:])
                        deferred_tail_leg = {
                            "goal": tail_wps[-1][0],
                            "map_goal": tail_wps[-1][0],
                            "surface": tail_wps[-1][1],
                            "stop_index": leg.get("stop_index"),
                            "corridor_waypoints": tail_wps,
                        }
                        leg = {
                            "goal": c_wps[farthest][0],
                            "map_goal": c_wps[farthest][0],
                            "surface": c_wps[farthest][1],
                            "stop_index": None,
                            "corridor_waypoints": list(c_wps[:farthest + 1]),
                        }
                        map_goal_xy = list(c_wps[farthest][0])
                if leg.get("stop_index") is None:
                    # Nudge intermediate chord waypoint onto nearest high-clearance cell if centerline is obstructed
                    safe_mask, _ = clearance_mask(g_obj, self.config["radius"] + 0.15)
                    g_idx = g_obj.index(map_goal_xy)
                    if g_idx < 0 or not safe_mask[g_idx]:
                        best = None
                        for idx, ok in enumerate(safe_mask):
                            if not ok:
                                continue
                            pt = g_obj.center(idx)
                            d = math.dist(pt, map_goal_xy)
                            if d <= 1.6 and (best is None or d < best[0]):
                                best = (d, pt)
                        if best is not None:
                            map_goal_xy = [round(best[1][0], 3), round(best[1][1], 3)]
            if isinstance(sub_grid, dict):
                raw_map_subgrid = deepcopy(sub_grid)
            if not t_mo.is_identity() or (isinstance(sub_grid, dict) and sub_grid.get("frame") != snap["grid"]["frame"]):
                goal_xy = [round(v, 4) for v in t_om.apply_point(map_goal_xy)]
                if isinstance(sub_grid, dict):
                    sub_grid = {
                        **sub_grid,
                        "frame": snap["grid"]["frame"],
                        "origin": t_om.transform_grid_origin(sub_grid["origin"]),
                    }
                row["last_t_map_odom"] = t_mo.to_list()
            else:
                goal_xy = list(map_goal_xy)
        elif isinstance(row.get("raw_map_subgrid"), dict) and (not t_mo.is_identity() or row["raw_map_subgrid"].get("frame") != snap["grid"]["frame"]):
            raw_map_subgrid = row["raw_map_subgrid"]
            goal_xy = [round(v, 4) for v in t_om.apply_point(map_goal_xy)]
            sub_grid = {
                **raw_map_subgrid,
                "frame": snap["grid"]["frame"],
                "origin": t_om.transform_grid_origin(raw_map_subgrid["origin"]),
            }
            row["last_t_map_odom"] = t_mo.to_list()
        prev_verified = row.get("terminal_verified")
        queue.pop(0)
        if deferred_tail_leg is not None:
            queue.insert(0, deferred_tail_leg)
        row["active_stop_index"] = leg.get("stop_index")
        row["current_surface"] = leg.get("surface", "paved")
        row["active_map_goal"] = map_goal_xy
        if raw_map_subgrid is not None:
            row["raw_map_subgrid"] = raw_map_subgrid
        if not (prev_verified and math.dist(pose_odom_xy, goal_xy) <= 0.085):
            row.pop("terminal_verified", None)
        row["rejected_nav"] = []
        row["navigation_failures"] = 0
        if isinstance(sub_grid, dict):
            row["loaded"] = sub_grid
            row["grid"] = sub_grid
        if isinstance(sub_layers, dict):
            row["semantic_layers"] = sub_layers
        row["goal"] = goal_xy
        stops = row.get("tour_stops") or []
        s_idx = leg.get("stop_index")
        if s_idx is not None and 0 <= s_idx < len(stops):
            for idx, st in enumerate(stops):
                if st.get("status") != "arrived":
                    st["status"] = "active" if idx == s_idx else "pending"
            row["destination"] = stops[s_idx]["resolution"]
        else:
            next_stop = next((i for i, st in enumerate(stops) if st.get("status") != "arrived"), None)
            if next_stop is not None:
                stops[next_stop]["status"] = "active"
                row["destination"] = stops[next_stop]["resolution"]
        return True

    def nav_step(self, row, snap, recovery=None, proposed_plan=None):
        if issue := self._bound_map_issue(row, check_marker=not row.get("loaded")):
            return self.finish(row, "BLOCKED", "BLOCKED", "点选的地图修订或已确认实体不匹配", code=issue)
        sources = self._active_map_source(row)
        if len(sources) != 1:
            if not sources and self.config.get("allow_mapless_navigation"):
                if not row.get("loaded"):
                    if not self._resolve_mapless_live_goal(row, snap):
                        return
                else:
                    row["loaded"] = snap["grid"]
            else:
                row["destination"] = dict(state="unavailable", query=row["target"], map_ref=row.get("map_ref"), candidates=[])
                return self.finish(row, "BLOCKED", "BLOCKED", "未找到唯一的已发布导航地图，请核对站点地图配置")
        else:
            source, = sources
            if row.get("map_ref") and not row.get("mapless_live") and row["map_ref"] != source["map_ref"]:
                return self.finish(row, "BLOCKED", "BLOCKED", "地图版本发生变化，需要重新解析地点")
            if not row.get("loaded"):
                needs_reloc = bool(
                    self.config.get("require_global_alignment")
                    or source["map_ref"]["frame"] == "map"
                    or (isinstance(snap.get("localization"), dict) and not snap["localization"].get("aligned"))
                )
                if needs_reloc:
                    reloc_state = self._ensure_global_relocalized(row, snap, source)
                    if reloc_state != "aligned":
                        return
                if not self.resolve_navigation_goal(row, snap, source):
                    return
        if not _frames_compatible(row["map_ref"]["frame"], snap, row):
            return self.finish(row,"BLOCKED","BLOCKED","现场定位或占用栅格与目标地图的坐标系不一致")
        if snap["stamp"] <= row.get("resume_after", 0):
            return
        self._refresh_active_leg_transform(row, snap)
        row["grid"] = row["loaded"]
        has_more_legs = bool(row.get("relay_queue"))
        stop_idx = row.get("active_stop_index")
        pass_through_m = (
            float(self.config.get("relay_pass_through_m", 2.2))
            if (self.config.get("execution_mode") == "continuous_path" and row.get("corridor_graph_mode") and recovery is None)
            else 0.12
        )
        while has_more_legs and stop_idx is None:
            dist_to_relay = math.dist(xy(snap["pose"]), row["goal"])
            can_handoff = (
                dist_to_relay <= pass_through_m
                if pass_through_m > 0.12
                else (bool(row.get("terminal_verified")) and dist_to_relay <= 0.12)
            )
            if not can_handoff:
                break
            self._activate_next_corridor_leg(row, snap)
            row["grid"] = row["loaded"]
            has_more_legs = bool(row.get("relay_queue"))
            stop_idx = row.get("active_stop_index")

        plan = proposed_plan if proposed_plan is not None else self.navigation_plan(row, snap)
        row["retries"] = 0
        if recovery and "previous_goal" in recovery and plan.get("state") == "WAYPOINT":
            verified = recovery["goal"]
            if verified in plan.get("departure_options",[]) and verified != plan["goal"]:
                points = [plan["through_points"][0],verified,*plan["through_points"][2:]]
                plan = {**plan,"goal":verified,"through_points":points,"path":points}
                if "global_path" in plan:
                    plan["global_path"] = [*points,*plan["global_path"][len(points):]]
        if recovery and plan["state"] == "WAYPOINT" and plan["goal"] != recovery["goal"]:
            recovery.update(goal=plan["goal"],after_ns=snap["scan_stamp_ns"])
            if "previous_goal" in recovery:
                recovery["departure_options"] = plan.get("departure_options",[plan["goal"]])
            self.recovery_event(row,recovery,"dynamic_recheck","路线更新，重新核对新的通行区段",
                                result="waiting",reason="review_segment_changed")
            return
        if plan["state"]=="COMPLETE":
            if has_more_legs:
                if stop_idx is not None:
                    if (math.dist(xy(snap["pose"]), row["goal"]) > .12
                            or (self.config.get("execution_mode") == "continuous_path" and row["sequence"] > 0
                                and not row.get("terminal_verified"))):
                        return self.finish(row, "RECOVERY_REQUIRED", "BLOCKED", "途经站点位姿与本机停靠回执尚未共同核验")
                    if abs(snap["pose"]["speed"]) > .025 or abs(snap["pose"]["yaw_rate"]) > .05:
                        return
                    stops = row.get("tour_stops") or []
                    if 0 <= stop_idx < len(stops):
                        t_mo_s = _active_t_map_odom(snap, row)
                        obs_map_s = [round(v, 4) for v in t_mo_s.apply_point(xy(snap["pose"]))] if not t_mo_s.is_identity() else xy(snap["pose"])
                        stops[stop_idx].update(status="arrived", arrived_at=time.time(),
                                               observed_xy=xy(snap["pose"]), observed_map_xy=obs_map_s,
                                               operation_id=row.get("terminal_verified"))
                        self.event(row, "stop_arrived",
                                   f"已核验到达第 {stop_idx + 1}/{len(stops)} 站：{stops[stop_idx]['name']}，继续前往下一站",
                                   stop_index=stop_idx + 1, total_stops=len(stops),
                                   place=stops[stop_idx]["name"], observed_xy=xy(snap["pose"]), observed_map_xy=obs_map_s)
                self._activate_next_corridor_leg(row, snap)
                row["grid"] = row["loaded"]
                self.save()
                return
            if (math.dist(xy(snap["pose"]), row["goal"]) > .085 or
                    self.config.get("execution_mode") == "continuous_path" and row["sequence"] > 0
                    and not row.get("terminal_verified")):
                return self.finish(row, "RECOVERY_REQUIRED", "BLOCKED", "终点位姿与本机停靠回执尚未共同核验")
            if abs(snap["pose"]["speed"]) <= .02 and abs(snap["pose"]["yaw_rate"]) <= .05:
                t_mo = _active_t_map_odom(snap, row)
                obs_map_xy = [round(v, 4) for v in t_mo.apply_point(xy(snap["pose"]))] if not t_mo.is_identity() else xy(snap["pose"])
                stops = row.get("tour_stops") or []
                if stops:
                    stops[-1].update(status="arrived", arrived_at=time.time(),
                                     observed_xy=xy(snap["pose"]), observed_map_xy=obs_map_xy,
                                     operation_id=row.get("terminal_verified"))
                summary_msg = (f"已完成 {len(stops)} 站长程巡航并在终点停稳"
                               if len(stops) > 1 else "到达地图中的地点入口并停稳")
                self.finish(row,"SUCCEEDED","ARRIVED",summary_msg, observed_xy=obs_map_xy,
                            odom_observed_xy=xy(snap["pose"]),
                            t_map_odom=t_mo.to_list(),
                            map_ref=row["map_ref"], goal=row.get("active_map_goal", row["goal"]),
                            initial_pose=row["initial_pose"],
                            final_pose=snap["pose"], bindings=row["bindings"],
                            distance_traveled_m=round(float(row.get("distance_traveled_m", 0.0)), 3),
                            locomotion_profile=row.get("locomotion_profile"),
                            planner_source=row.get("planner_source", "local"),
                            **({"relocalization": deepcopy(row["relocalization_receipt"])} if isinstance(row.get("relocalization_receipt"), dict) else {}),
                            **({"topology_plan": deepcopy(row["topology_plan"])} if isinstance(row.get("topology_plan"), dict) else {}),
                            **({"tour_stops": [{k: v for k, v in s.items() if k != "resolution"} for s in stops]} if len(stops) > 1 else {}),
                            **({"destination":row["destination"]} if row.get("destination") else {}))
        elif (plan["state"]=="WAYPOINT" and row["sequence"] < self.config["max_goals"]
                and row.get("navigation_failures",0) < 3):
            row.pop("blocked_since",None)
            self.start_leg(row,snap,plan,"navigate",recovery)
        elif not recovery and time.monotonic()-row.setdefault("blocked_since",time.monotonic()) > 12:
            self.finish(row, "BLOCKED", "BLOCKED", "发布地图与当前观测之间没有可通行的局部路线",
                        plan_reason=plan.get("reason"))

    def _resolve_mapless_live_goal(self, row, snap):
        """Resolve coordinate/GNSS targets directly against the live rolling grid when no map is published (ROAM mode)."""
        frame = snap["grid"]["frame"]
        ref = {"id": "live-rolling-window", "revision": "0" * 64, "frame": frame, "digest": "0" * 64}
        area = list(self.config["area"]["bounds"])
        x0, y0, x1, y1 = area
        enu_origin = self.config.get("enu_origin")
        live_g = Grid(snap["grid"])
        start_xy = xy(snap["pose"])
        queries = _parse_tour_queries(row["target"])
        resolved_stops = []
        relay_queue = []
        total_planned_m = 0.0
        cursor_xy = start_xy

        for idx, query in enumerate(queries):
            gnss_pair = _parse_gnss_query(query)
            local_pair = None if gnss_pair is not None else _parse_local_xy_query(query)
            if gnss_pair is not None:
                if not (isinstance(enu_origin, list) and len(enu_origin) == 3):
                    return self.finish(row, "BLOCKED", "BLOCKED", "无预建图模式下解析经纬度需配置站点 enu_origin", map_ref=ref) or False
                basis = _tracking_scope(snap)
                t_mo = _geodetic_transform(snap,basis,enu_origin,"map")
                if t_mo is None:
                    return self.finish(row,"BLOCKED","BLOCKED","经纬度目标缺少与当前底盘同源的地理配准",map_ref=ref) or False
                row["geodetic_tracking"] = basis
                lat_deg, lon_deg = gnss_pair
                east_m, north_m, _ = lla_to_enu(lat_deg, lon_deg, float(enu_origin[2]), enu_origin)
                goal = [round(v,3) for v in t_mo.inverse().apply_point((east_m,north_m))]
                label = f"GPS({lat_deg:.5f},{lon_deg:.5f})"
                zone = "mapless_gnss"
                zone_label = "无预建图 GPS/ENU 直航"
            elif local_pair is not None:
                goal = [round(float(local_pair[0]), 3), round(float(local_pair[1]), 3)]
                label = f"坐标({goal[0]:.2f},{goal[1]:.2f})"
                zone = "mapless_local_xy"
                zone_label = "无预建图局部滚动坐标"
            else:
                escalated_goal = self._try_cloud_mapless_escalation(row, query, snap)
                if escalated_goal is not None:
                    goal, label, zone_label = escalated_goal
                    zone = "cloud_escalated_xy"
                else:
                    area_alias = next(iter(self.config.get("area", {}).get("aliases", [])), "当前试验区")
                    reason = (
                        f"当前尚未建立持久化语义地图，无法在未知区域直接定位纯语义名称「{query}」；"
                        f"可先执行「探索{area_alias}并建图」，或直接下发 GPS 经纬度 / 局部坐标 (x, y) 进行 ROAM 在线滚动导航"
                    )
                    esc_info = row.get("cloud_escalation")
                    if isinstance(esc_info, dict) and esc_info.get("proposal") and esc_info["proposal"].get("diagnosis"):
                        reason = f"{reason}（云端诊断：{esc_info['proposal']['diagnosis']}）"
                    row["diagnosis_override"] = {
                        "severity": "warning",
                        "boundary_kind": "mapless_semantic_unknown",
                        "title": "任务边界上报：无预建图模式下缺少先验语义地标（零误动作拦截）",
                        "summary": reason,
                        "suggestions": [
                            f"若在室内无 GPS 场景，建议先下发「探索{area_alias}并建图」建立多视角语义地标",
                            "若在室外或已知相对方位，可直接下发「前往经纬度: lat, lon」或「前往局部坐标 (3.0, 0.0)」利用实时滚动局部代价图直航",
                        ],
                        "candidate_commands": [f"探索{area_alias}并建图", "前往局部坐标 (2.5, 0.0)"],
                    }
                    self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref)
                    return False

            if not (x0 <= goal[0] <= x1 and y0 <= goal[1] <= y1):
                reason = f"无预建图目标 {label} ({goal[0]:.2f}, {goal[1]:.2f}) 超出站点允许安全边界 {area}"
                self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref)
                return False
            cell_idx = live_g.index(goal)
            if cell_idx >= 0 and live_g.cells[cell_idx] == 100:
                reason = f"无预建图目标 {label} 在当前实时激光栅格中位于已知障碍物内"
                self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref)
                return False

            res = {
                "state": "resolved",
                "query": query,
                "entity_id": f"mapless.target.{idx + 1}",
                "name": label,
                "environment": self.config.get("environment", "hardware"),
                "zone": zone,
                "zone_label": zone_label,
                "entrance_pose": [goal[0], goal[1], 0.0],
                "map_ref": ref,
                "candidates": [{"name": label, "state": "confirmed"}],
            }
            row["destination"] = res
            resolved_stops.append({
                "index": idx + 1,
                "query": query,
                "entity_id": res["entity_id"],
                "name": label,
                "zone_label": zone_label,
                "environment": res["environment"],
                "goal": goal,
                "status": "pending",
                "resolution": res,
            })
            total_planned_m += math.dist(cursor_xy, goal)
            relay_queue.append({"goal": goal, "map_goal": goal, "surface": "paved", "stop_index": idx})
            cursor_xy = goal

        row.update(
            mapless_live=True,
            map_ref=ref,
            loaded=snap["grid"],
            grid=snap["grid"],
            area=area,
            map_area=area,
            initial_pose=snap["pose"],
            markers=[],
            phase="NAVIGATING",
            avoid=[],
            tour_stops=resolved_stops,
            relay_queue=relay_queue,
            planned_total_m=round(total_planned_m, 2),
        )
        self._activate_next_corridor_leg(row, snap)
        self.event(
            row,
            "destination_resolved",
            "无预建图在线滚动模式：已解析目标坐标，基于实时局部占据栅格滚动规划推进",
            goal=row["goal"],
            map_ref=ref,
            destination=resolved_stops[0]["resolution"],
            mapless=True,
        )
        return True

    def navigation_plan(self, row, snap):
        body = dict(published_grid=row["loaded"], live_grid=snap["grid"], pose=xy(snap["pose"]),
                    observed_prefix=self.config.get("observed_prefix",False),
                    allow_live_window=bool(self.config.get("allow_live_window", False) or row.get("mapless_live", False)),
                    goal=row["goal"], bounds=row["area"], footprint_radius=self.config["radius"],
                    clearance_margin_m=self.config.get("clearance_margin_m",0.),
                    departure_lookahead_m=(row.get("recovery") or {}).get("departure_lookahead_m",0.),
                    max_step=self.config["max_step"], avoid=row["avoid"],
                    execution_mode=self.config.get("execution_mode", "waypoint"),
                    rejected=[*row.get("rejected_nav", []),*(row.get("recovery") or {}).get("rejected_departures",[])][-12:])
        sem_layers = row.get("semantic_layers") or self.config.get("semantic_layers")
        if isinstance(sem_layers, dict):
            body["semantic_layers"] = sem_layers
            if type(snap.get("stamp")) is int:
                body["stamp_ns"] = snap["stamp"]
        plan = self.service(row, ROUTE, body)
        if "semantic_prior_stale" in plan or "semantic_source_ref" in plan:
            row["last_route_semantic"] = {
                "stale": plan.get("semantic_prior_stale"),
                "source_ref": plan.get("semantic_source_ref"),
            }
        return plan

    def resolve_navigation_goal(self, row, snap, source):
        ref = source["map_ref"]
        publication = self.service(row, LOAD, {"map_id":ref["id"], "revision":ref["revision"]})
        if publication.get("status") != "ok" or publication.get("map_ref") != ref or publication["grid"]["frame"] != ref["frame"]:
            raise ValueError("map_load_binding_mismatch")
        binding = row.get("entity_binding")
        if binding and not _selected_marker(binding, publication):
            self.finish(row, "BLOCKED", "BLOCKED", "地图缺少点选的已确认实体", map_ref=ref, code="entity_binding_mismatch")
            return False
        manifest = publication.get("manifest") or {}
        meta = manifest.get("metadata") if isinstance(manifest.get("metadata"), dict) else {}
        corridor_graph_mode = bool(manifest.get("corridor_graph") or meta.get("corridor_graph"))
        walk_graph = manifest.get("walk_graph") or meta.get("walk_graph")
        map_area = list(source["area"])
        t_mo = _active_t_map_odom(snap, row)
        pad_m = 25.0 if corridor_graph_mode else (1.0 if not t_mo.is_identity() else 0.0)
        exec_area = _odom_exec_area(map_area, t_mo, pad=pad_m)
        row.update(map_ref=ref, grid=publication["grid"], area=exec_area, map_area=map_area,
                   initial_pose=snap["pose"], markers=source["markers"],
                   scene_geometry=publication.get("scene_geometry"),
                   coverage=source["coverage"], corridor_graph_mode=corridor_graph_mode, walk_graph=walk_graph)
        if isinstance(publication.get("semantic_layers"), dict):
            row["semantic_layers"] = publication["semantic_layers"]

        if self.config.get("require_global_alignment"):
            if not _is_global_aligned(snap, row):
                loc = snap.get("localization") if isinstance(snap, dict) else None
                mode_label = (loc or {}).get("mode", "UNALIGNED")
                reason = f"全局定位尚未完成对齐（当前状态：{mode_label}），单天线 GPS 需在开阔区安全短基线对齐或加载室内 FAST-LIVO2 结构地图重定位"
                row["diagnosis_override"] = {
                    "severity": "warning",
                    "boundary_kind": "localization_unaligned",
                    "title": "任务边界上报：全局 map↔odom 定位尚未收敛（零误动作拦截）",
                    "summary": reason,
                    "suggestions": [
                        "未向底盘下发盲目远航指令；若在室外，请确认 GPS/RTK 信号有效并允许自动短基线重定位",
                        "若在室内无 GPS 区域启动，请确认已注册含室内结构层的 FAST-LIVO2 高精地图或先验位姿",
                    ],
                    "candidate_commands": [],
                }
                self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref)
                return False

        queries = [_bound_query(binding)] if binding else _parse_tour_queries(row["target"])
        reasons = {"unknown":"地图中没有与该名称匹配的地点","ambiguous":"该名称对应多个地点，请指定室内、室外或完整名称",
                   "unconfirmed":"匹配到的地点尚未核验", "unavailable":"地点的坐标系或停靠位尚未核验",
                   "all_unavailable":"匹配到的同类设施当前全部处于占用或不可用状态"}
        x0, y0, x1, y1 = map_area
        pub_grid = Grid(publication["grid"])
        pub_safe = None if corridor_graph_mode else clearance_mask(pub_grid, self.config["radius"])[0]
        loc_id = row.get("locomotion_profile") or self.config.get("locomotion_profile", "lingao_wheeled")
        prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
        min_step = float(prof["min_steppable"]) if corridor_graph_mode else 0.0
        enu_origin = meta.get("enu_origin") or manifest.get("enu_origin") or self.config.get("enu_origin")
        max_snap_m = float(self.config.get("max_gnss_snap_m", 12.0))
        t_mo = _active_t_map_odom(snap, row)
        start_map_xy = t_mo.apply_point(xy(snap["pose"])) if not t_mo.is_identity() else xy(snap["pose"])
        resolved_stops = []
        patrol_text = (
            row.get("text")
            if is_topological_patrol_query(row.get("text", ""))
            else (row["target"] if is_topological_patrol_query(row.get("target", "")) else None)
        )
        if not binding and patrol_text is not None and corridor_graph_mode and isinstance(walk_graph, dict):
            topo_reply = self.service(row, TOPOLOGY_PATROL, {
                "query": patrol_text,
                "walk_graph": walk_graph,
                "structures": walk_graph.get("structures") or manifest.get("structures") or meta.get("structures") or [],
                "semantic": publication["semantic"],
                "pose": [round(float(start_map_xy[0]), 3), round(float(start_map_xy[1]), 3)],
                "locomotion_profile": loc_id,
                "min_steppable": min_step,
            })
            if topo_reply.get("status") != "ok":
                raise ValueError("topological_patrol_invalid_reply")
            row["topology_plan"] = {k: v for k, v in topo_reply.items() if k not in ("status", "stops")}
            if topo_reply.get("state") != "resolved":
                reason = topo_reply.get("reason") or "目标建筑或区域无法构成闭合可通行拓扑环路"
                b_kind = topo_reply.get("boundary_kind") or "topology_loop_disconnected"
                row["diagnosis_override"] = {
                    "severity": "warning",
                    "boundary_kind": b_kind,
                    "title": "任务边界上报：拓扑环路不可闭合或越障受阻（零误动作拦截）",
                    "summary": reason,
                    "suggestions": topo_reply.get("suggestions") or [
                        "未向底盘下发任何运动指令；请检查目标建筑外围是否存在完整连通的可通行步道环",
                    ],
                    "candidate_commands": topo_reply.get("candidate_commands") or [],
                }
                self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref, topology_plan=row["topology_plan"])
                return False
            raw_topo_stops = list(topo_reply.get("stops") or [])
            if len(raw_topo_stops) >= 3 and math.dist(start_map_xy, raw_topo_stops[0]["goal"]) <= 0.45:
                raw_topo_stops = raw_topo_stops[1:]
            for idx, item in enumerate(raw_topo_stops):
                goal = [float(item["goal"][0]), float(item["goal"][1])]
                index = pub_grid.index(goal)
                in_bounds = (
                    _frames_compatible(ref["frame"], snap, row)
                    and index >= 0
                    and (x0 <= goal[0] <= x1 and y0 <= goal[1] <= y1)
                )
                if not in_bounds or pub_grid.cells[index] != 0:
                    self.finish(row, "BLOCKED", "BLOCKED", f"拓扑锚点 {item['name']} 未通过本机区域或净距核验",
                                map_ref=ref, topology_plan=row["topology_plan"])
                    return False
                topo_res = {
                    "state": "resolved",
                    "query": item["name"],
                    "entity_id": item["entity_id"],
                    "name": item["name"],
                    "environment": item.get("environment", "outdoor"),
                    "zone": "topology_patrol",
                    "zone_label": item.get("zone_label", "拓扑环路锚点"),
                    "entrance_pose": [goal[0], goal[1], 0.0],
                    "node_id": item["node_id"],
                    "map_ref": ref,
                    "candidates": [{"name": item["name"], "state": "confirmed"}],
                }
                row["destination"] = topo_res
                resolved_stops.append({
                    "index": idx + 1,
                    "query": item["name"],
                    "node_id": item["node_id"],
                    "entity_id": item["entity_id"],
                    "name": item["name"],
                    "zone_label": topo_res["zone_label"],
                    "environment": topo_res["environment"],
                    "goal": goal,
                    "status": "pending",
                    "resolution": topo_res,
                })
            queries = []
        for idx, query in enumerate(queries):
            gnss_pair = _parse_gnss_query(query)
            if gnss_pair is not None:
                if not (isinstance(enu_origin, list) and len(enu_origin) == 3 and isinstance(walk_graph, dict)):
                    reason = "当前站点未配置 WGS84 ENU 基准站原点或可吸附拓扑路网"
                    self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref)
                    return False
                lat_deg, lon_deg = gnss_pair
                east_m, north_m, _ = lla_to_enu(lat_deg, lon_deg, float(enu_origin[2]), enu_origin)
                snap_res = snap_enu_to_walk_graph(
                    east_m, north_m, walk_graph, min_steppable=min_step, max_snap_m=max_snap_m,
                    surface_steppable=SURFACE_STEPPABLE,
                )
                if not snap_res["admitted"]:
                    known_names = [m.get("label") or m.get("name") for m in (source.get("markers") or []) if m.get("status") == "confirmed"]
                    dist_txt = f"{snap_res['snap_distance_m']:.1f} m" if snap_res["snap_distance_m"] is not None else "未知"
                    reason = (
                        f"经纬度目标 ({lat_deg:.6f}, {lon_deg:.6f}) 投射至站心 ENU ({east_m:.1f}, {north_m:.1f}) m，"
                        f"距最近可通行步道 {dist_txt}（超出安全吸附门限 {max_snap_m:.1f} m 或落入建筑/禁行地形）"
                    )
                    row["diagnosis_override"] = {
                        "severity": "warning",
                        "boundary_kind": "gnss_off_network",
                        "title": "任务边界上报：GPS 经纬度目标偏离可通行步道网（零误动作拦截）",
                        "summary": reason,
                        "suggestions": [
                            "未向底盘下发任何速度指令；严禁机器人直线横穿楼宇、花坛或未探明草坪",
                            "请核对经纬度是否位于已建图步道 12m 吸附范围内，或改发下方邻近语义地标指令",
                        ],
                        "candidate_commands": [f"前往{name}" for name in known_names[:5] if name],
                    }
                    row["tour_stops"] = resolved_stops + [{"index": idx + 1, "query": query, "name": query, "status": "blocked"}]
                    self.finish(row, "BLOCKED", "BLOCKED", reason, map_ref=ref, gnss_rejection=snap_res)
                    return False
                goal = snap_res["snapped_xy"]
                gnss_label = f"GPS({lat_deg:.5f},{lon_deg:.5f})"
                gnss_res = {
                    "state": "resolved",
                    "query": query,
                    "entity_id": f"gnss.waypoint.{idx + 1}",
                    "name": gnss_label,
                    "environment": "outdoor",
                    "zone": "gnss_enu",
                    "zone_label": f"RTK-ENU 吸附 ({snap_res['snap_distance_m']:.2f}m)",
                    "entrance_pose": [goal[0], goal[1], 0.0],
                    "gnss_wgs84": [lat_deg, lon_deg],
                    "raw_enu": snap_res["raw_enu"],
                    "snap_distance_m": snap_res["snap_distance_m"],
                    "map_ref": ref,
                    "candidates": [{"name": gnss_label, "state": "confirmed"}],
                }
                row["destination"] = gnss_res
                resolved_stops.append({
                    "index": idx + 1,
                    "query": query,
                    "entity_id": gnss_res["entity_id"],
                    "name": gnss_label,
                    "zone_label": gnss_res["zone_label"],
                    "environment": "outdoor",
                    "goal": [float(goal[0]), float(goal[1])],
                    "gnss_wgs84": [lat_deg, lon_deg],
                    "snap_distance_m": snap_res["snap_distance_m"],
                    "status": "pending",
                    "resolution": gnss_res,
                })
                continue

            resolve_req = {"map_ref":ref, "query":query, "semantic":publication["semantic"]}
            if binding or isinstance(publication.get("scene_graph"), dict):
                resolve_req["use_scene_graph"] = True
                resolve_req["scene_graph"] = publication.get("scene_graph")
                resolve_req["robot_pose"] = [float(start_map_xy[0]), float(start_map_xy[1])]
                if isinstance(walk_graph, dict):
                    resolve_req["walk_graph"] = walk_graph
                with self.lock:
                    if self.unavailable_entity_ids:
                        resolve_req["unavailable_entity_ids"] = sorted(self.unavailable_entity_ids)
            resolution = self.service(row, RESOLVE, resolve_req)
            if binding and (resolution.get("state") != "resolved" or resolution.get("entity_id") != binding["entity_id"]):
                self.finish(row, "BLOCKED", "BLOCKED", "解析结果与点选的已确认实体不符", map_ref=ref, code="entity_binding_mismatch")
                return False
            if (resolution.get("query") != query or resolution.get("map_ref") != ref or
                    resolution.get("state") not in {*reasons,"resolved","resolved_set"} or not isinstance(resolution.get("candidates"),list)):
                raise ValueError("semantic_resolution_binding_mismatch")
            if resolution["state"] == "resolved_set":
                set_entities = resolution.get("entities") or resolution.get("candidates") or []
                if not set_entities:
                    self.finish(row, "BLOCKED", "BLOCKED", "未匹配到任何已核验的巡检设施", destination=resolution, map_ref=ref)
                    return False
                by_id = {m.get("entity_id"): m for m in publication["semantic"]}
                verified_batch = []
                for ent in set_entities:
                    marker = by_id.get(ent.get("entity_id"))
                    if marker is None or marker.get("state") != "confirmed" or not marker.get("entrance_pose"):
                        raise ValueError("semantic_destination_not_in_publication")
                    g_xy = marker["entrance_pose"][:2]
                    g_idx = pub_grid.index(g_xy)
                    in_b = (marker.get("frame", ref["frame"]) == ref["frame"]
                            and _frames_compatible(ref["frame"], snap, row)
                            and g_idx >= 0 and (x0 <= g_xy[0] <= x1 and y0 <= g_xy[1] <= y1))
                    c_ok = in_b and (pub_grid.cells[g_idx] == 0 if corridor_graph_mode else pub_safe[g_idx])
                    if not c_ok:
                        self.finish(row, "BLOCKED", "BLOCKED", f"巡检目标「{marker['name']}」停靠位未通过净距核验",
                                    destination=resolution, map_ref=ref)
                        return False
                    verified_batch.append((marker, ent))
                # Order batch inspection stops greedily by walk_graph / Euclidean distance from current cursor
                rem = list(verified_batch)
                order_cursor = resolved_stops[-1]["goal"] if resolved_stops else start_map_xy
                while rem:
                    best_i = 0
                    best_d = float("inf")
                    for bi, (mk, _ent) in enumerate(rem):
                        d_m = math.hypot(mk["entrance_pose"][0] - order_cursor[0], mk["entrance_pose"][1] - order_cursor[1])
                        if corridor_graph_mode and isinstance(walk_graph, dict):
                            segs_b, seg_len_b, _ = _topological_walk_route(walk_graph, order_cursor, mk["entrance_pose"][:2], min_steppable=min_step)
                            if segs_b is not None:
                                d_m = seg_len_b
                        if d_m < best_d:
                            best_d, best_i = d_m, bi
                    mk, ent = rem.pop(best_i)
                    obs_sources = [
                        {
                            "source_id": o.get("source_id"),
                            "source_kind": o.get("source_kind"),
                            "evidence_ref": o.get("evidence_ref"),
                            "stamp_s": o.get("stamp_s"),
                        }
                        for o in (mk.get("observations") or [])[:8]
                        if isinstance(o, dict)
                    ]
                    stop_res = {
                        **resolution,
                        "state": "resolved",
                        "entity_id": mk["entity_id"],
                        "name": mk["name"],
                        "zone": mk.get("zone"),
                        "zone_label": mk.get("zone_label"),
                        "environment": mk.get("environment"),
                        "entrance_pose": mk["entrance_pose"],
                        "source_kind": mk.get("source_kind") or ent.get("source_kind"),
                        "evidence_ref": mk.get("evidence_ref") or ent.get("evidence_ref"),
                        "observation_sources": obs_sources or list(ent.get("observation_sources") or []),
                        "candidates": [ent],
                    }
                    order_cursor = [float(mk["entrance_pose"][0]), float(mk["entrance_pose"][1])]
                    resolved_stops.append({
                        "index": len(resolved_stops) + 1,
                        "query": query,
                        "entity_id": mk["entity_id"],
                        "name": mk["name"],
                        "zone_label": mk.get("zone_label") or "",
                        "environment": mk.get("environment") or "",
                        "goal": order_cursor,
                        "status": "pending",
                        "resolution": stop_res,
                    })
                row["destination"] = resolution
                continue
            if resolution["state"] != "resolved":
                row["destination"] = resolution
                row["tour_stops"] = resolved_stops + [{"index": idx + 1, "query": query, "name": query, "status": "blocked"}]
                prefix = f"第 {idx + 1} 站（{query}）" if len(queries) > 1 else ""
                reason = (prefix + "：" if prefix else "") + reasons[resolution["state"]]
                if resolution["state"] == "ambiguous":
                    reason += "：" + "、".join(m["name"] for m in resolution["candidates"][:8])
                self.finish(row, "BLOCKED", "BLOCKED", reason, destination=resolution, map_ref=ref)
                return False
            matches = [m for m in publication["semantic"] if m.get("entity_id") == resolution.get("entity_id")]
            if len(matches) != 1 or len(resolution["candidates"]) != 1:
                raise ValueError("semantic_destination_not_in_publication")
            marker, = matches
            candidate, = resolution["candidates"]
            facts = ("entity_id","name","environment","zone","zone_label")
            if (marker["state"] != "confirmed" or candidate.get("state") != "confirmed"
                    or any(marker.get(k) != candidate.get(k) or marker.get(k) != resolution.get(k) for k in facts)
                    or marker.get("entrance_pose") != resolution.get("entrance_pose")):
                raise ValueError("semantic_destination_not_in_publication")
            goal = marker["entrance_pose"][:2]
            index = pub_grid.index(goal)
            if not resolution.get("observation_sources") and isinstance(marker.get("observations"), list):
                resolution["observation_sources"] = [
                    {
                        "source_id": o.get("source_id"),
                        "source_kind": o.get("source_kind"),
                        "evidence_ref": o.get("evidence_ref"),
                        "stamp_s": o.get("stamp_s"),
                    }
                    for o in marker["observations"][:8]
                    if isinstance(o, dict)
                ]
            if not resolution.get("evidence_ref"):
                resolution["evidence_ref"] = marker.get("evidence_ref") or (
                    marker["observations"][0].get("evidence_ref")
                    if isinstance(marker.get("observations"), list) and marker["observations"]
                    else None
                )
            if not resolution.get("source_kind"):
                resolution["source_kind"] = marker.get("source_kind") or (
                    marker["observations"][0].get("source_kind")
                    if isinstance(marker.get("observations"), list) and marker["observations"]
                    else None
                )
            row["destination"] = resolution
            in_bounds = (marker.get("frame",ref["frame"]) == ref["frame"]
                         and _frames_compatible(ref["frame"], snap, row)
                         and index >= 0 and (x0 <= goal[0] <= x1 and y0 <= goal[1] <= y1))
            clear_ok = in_bounds and (pub_grid.cells[index] == 0 if corridor_graph_mode else pub_safe[index])
            if not clear_ok:
                resolution["state"] = "unavailable"
                self.finish(row, "BLOCKED", "BLOCKED", "地点停靠位未通过本机坐标系、区域或车身净距核验",
                            destination=resolution, map_ref=ref)
                return False
            resolved_stops.append({
                "index": len(resolved_stops) + 1,
                "query": query,
                "entity_id": resolution["entity_id"],
                "name": resolution["name"],
                "zone_label": resolution.get("zone_label") or "",
                "environment": resolution.get("environment") or "",
                "goal": [float(goal[0]), float(goal[1])],
                "status": "pending",
                "resolution": resolution,
            })

        t_mo = _active_t_map_odom(snap, row)
        start_map_xy = t_mo.apply_point(xy(snap["pose"])) if not t_mo.is_identity() else xy(snap["pose"])
        relay_queue = []
        planned_points = [start_map_xy]
        total_planned_m = 0.0
        cursor_xy = start_map_xy
        for s_idx, stop in enumerate(resolved_stops):
            if corridor_graph_mode and isinstance(walk_graph, dict):
                segs, seg_len, rejected_surf = _topological_walk_route(
                    walk_graph, cursor_xy, stop["goal"], min_steppable=min_step,
                )
                if segs is None:
                    row["tour_stops"] = [{k: v for k, v in s.items() if k != "resolution"} for s in resolved_stops]
                    surf_text = "、".join(sorted(rejected_surf)) or "高路缘/台阶地形"
                    reason = (f"地形越障边界拦截：前往「{stop['name']}」需经过 {surf_text}，"
                              f"低于当前 {prof['label']} 准入门限（steppable < {min_step:.2f}）")
                    row["diagnosis_override"] = {
                        "severity": "warning",
                        "boundary_kind": "locomotion_terrain_boundary",
                        "title": "任务边界上报：超出轮式底盘地形越障边界（零误动作拦截）",
                        "summary": reason,
                        "suggestions": [
                            f"当前底盘为 {prof['label']}（离地间隙 {prof['ground_clearance_m']*1000:.0f} mm），已拒绝驶入不可越障路段",
                            "若在四足机器人（Unitree Go1 / quadruped_legged）部署，切换 locomotion_profile 即可放行 steppable ≥ 0.35 路段",
                        ],
                        "candidate_commands": [],
                    }
                    self.finish(row, "BLOCKED", "BLOCKED", reason, destination=stop["resolution"], map_ref=ref)
                    return False
                total_planned_m += seg_len
                hd_res = meta.get("hd_resolution_m") or meta.get("tile_resolution_m") or min(float(pub_grid.resolution), 0.40)
                merged_legs = _merge_corridor_relay_legs(
                    cursor_xy,
                    segs,
                    area_bounds=map_area,
                    stop_index=s_idx,
                    tile_resolution_m=hd_res,
                    max_step_m=self.config["max_step"],
                )
                relay_queue.extend(merged_legs)
                for wp, _ in segs:
                    planned_points.append(wp)
                stop["surface"] = segs[-1][1]
            else:
                total_planned_m += math.dist(cursor_xy, stop["goal"])
                relay_queue.append({"goal": stop["goal"], "map_goal": stop["goal"], "surface": "paved", "stop_index": s_idx})
                planned_points.append(stop["goal"])
                stop["surface"] = "paved"
            cursor_xy = stop["goal"]

        row.update(loaded=publication["grid"], raw_map_subgrid=deepcopy(publication["grid"]),
                   phase="NAVIGATING", avoid=publication.get("avoid", []),
                   tour_stops=resolved_stops, relay_queue=relay_queue,
                   planned_total_m=round(total_planned_m, 2))
        self._activate_next_corridor_leg(row, snap)
        first_res = resolved_stops[0]["resolution"]
        detail = (f"已解析全链路 {len(resolved_stops)} 个巡航站点（总规划约 {total_planned_m:.1f} m），启动走廊接力导航"
                  if len(resolved_stops) > 1 or len(relay_queue) > 0
                  else "从已发布地图解析到核验过的入口")
        self.event(row, "destination_resolved", detail, goal=row["goal"],
                   marker_id=first_res["entity_id"], map_ref=ref, destination=first_res,
                   total_stops=len(resolved_stops), planned_total_m=round(total_planned_m, 2))
        return True

    def recovery_event(self, row, recovery, kind, message, **proof):
        evidence = {"result":"waiting","required_clearance_m":.55,**proof}
        self.event(row,kind,message,operation_id=recovery["operation_id"],task_operation_id=row["operation_id"],
                   map_ref=row["map_ref"],gateway_boot_id=recovery.get("boot"),**evidence)

    def recovery_blocked(self, row, recovery, detail):
        self.recovery_event(row,recovery,"dynamic_blocked",detail,result="blocked",
                            reason="corridor_clearance_unverified")
        self.finish(row,"BLOCKED","BLOCKED",detail,map_ref=row["map_ref"],final_pose=row["pose"],
                    operation_id=row["operation_id"])

    def stationary_review(self, row, snapshot):
        recovery = row["recovery"]
        if time.time()-recovery.get("last_check",0) < .65:
            return
        recovery["last_check"] = time.time()
        if recovery["goal"] is None:
            plan = self.navigation_plan(row, snapshot)
            if plan.get("state") == "WAYPOINT":
                recovery.update(goal=plan["goal"], after_ns=max(recovery["after_ns"], snapshot["scan_stamp_ns"]))
            return
        proposed_plan = None
        if "previous_goal" in recovery:
            proposed_plan = self.navigation_plan(row,snapshot)
            if proposed_plan.get("state") != "WAYPOINT":
                return
            fresh = proposed_plan.get("departure_options",[proposed_plan["goal"]])
            if fresh != recovery.get("departure_options"):
                recovery.update(goal=proposed_plan["goal"],departure_options=fresh,after_ns=snapshot["scan_stamp_ns"])
                return
        samples,clock = self.rover.review_window()
        samples = [item for item in samples if item["dynamic"].get("scan_ref","").startswith(recovery["boot"]+"-")]
        probe = dict(goal=recovery["goal"],samples=samples,after_ns=recovery["after_ns"],clock_ns=clock)
        if "previous_goal" in recovery:
            probe["previous_goal"] = recovery["previous_goal"]
            probe["candidate_goals"] = recovery.get("departure_options",[recovery["goal"]])
        requested_at = time.monotonic()
        proof = self.service(row,CORRIDOR,probe)
        row["retries"] = 0
        recovery["proof"] = proof
        signature = [proof.get("result"),proof.get("reason"),proof.get("clear_samples")]
        if recovery.get("last_proof") != signature or time.time()-recovery.get("last_event",0)>3:
            recovery.update(last_proof=signature,last_event=time.time())
            self.recovery_event(row,recovery,"dynamic_recheck","Agent 正对照新鲜激光、车体包络和动态轨迹",**proof)
        if proof.get("result") == "clear":
            if "previous_goal" in recovery:
                if (proof.get("original_tracks_clear") is not True or proof.get("goal") not in probe["candidate_goals"]
                        or proof.get("previous_goal") != recovery["previous_goal"]
                        or not finite(proof.get("clearance_m")) or proof["clearance_m"] < .55
                        or type(proof.get("clear_samples")) is not int or proof["clear_samples"] < 5
                        or type(proof.get("clear_span_ms")) is not int or proof["clear_span_ms"] < 650
                        or type(proof.get("last_stamp_ns")) is not int or not 0 <= clock-proof["last_stamp_ns"] <= 300_000_000):
                    return
                recovery["goal"] = proof["goal"]
                recovery["proof_valid_until"] = requested_at+.30
            self.nav_step(row,snapshot,recovery,proposed_plan)
        elif recovery.get("static_replan_allowed") and proof.get("reason") == "insufficient_clearance":
            if (len(recovery.get("rejected_departures",[])) >= 4 or "previous_goal" in recovery and
                    (proof.get("last_stamp_ns") or 0)-recovery["after_ns"] < 650_000_000):
                return
            old = recovery.get("previous_goal",recovery["goal"])
            recovery["departure_lookahead_m"] = min(self.config["max_step"],math.dist(xy(snapshot["pose"]),old))
            rejected = recovery.setdefault("rejected_departures",[])
            if not any(r["goal"] == recovery["goal"] for r in rejected):
                rejected.append(dict(start=xy(snapshot["pose"]),goal=recovery["goal"]))
            plan = self.navigation_plan(row,snapshot)
            alternative = plan.get("goal") if plan.get("state") == "WAYPOINT" else None
            if isinstance(alternative,list) and len(alternative)==2 and all(finite(v) for v in alternative):
                if math.dist(alternative,recovery["goal"]) >= snapshot["grid"]["resolution"]:
                    recovery.update(previous_goal=old,goal=alternative,after_ns=snapshot["scan_stamp_ns"],
                                    departure_options=plan.get("departure_options",[alternative]))
                    self.recovery_event(row,recovery,"dynamic_recheck","现场占用图给出另一条路线，等待新观测同时复核原冲突带和新扫掠区",
                                        reason="checking_alternate_corridor",previous_goal=old,goal=alternative,
                                        candidates=recovery["departure_options"])

    @staticmethod
    def gateway_boot(event):
        identifier = event.get("event_id","")
        if not isinstance(identifier,str) or not identifier.startswith("gateway-"):
            return None
        return identifier.removeprefix("gateway-").rpartition("-")[0] or None

    def monitor_native(self, row, active, report):
        code = report.get("code")
        boot = self.gateway_boot(report)
        if boot is None:
            return
        if active.setdefault("gateway_boot",boot) != boot:
            active["boot_changed"] = True
            return
        if code not in NATIVE_REVIEW_CODES or not self.config.get("clearance_timeout_s") or active["mode"]!="navigate":
            return
        review = active.get("dynamic_review")
        if review is None and code != "navigation.dynamic_clear":
            leg_limit = float(self.config.get("leg_timeout_s", 75 if active.get("continuous") else 43))
            limit = min(active["started"] + leg_limit - 5, time.time() + self.config["clearance_timeout_s"])
            review = active["dynamic_review"] = dict(operation_id=active["id"],boot=boot,deadline=limit,
                                                     started=time.time(),last_native_stamp=0)
            row["phase"] = "RECHECKING_CLEARANCE"
            self.recovery_event(row,review,"dynamic_hold","局部运行时请求停车等待，Agent 复查原路段",
                                reason=code,clearance_m=report.get("data",{}).get("plan",{}).get("clearance_m"))
        if review is None or code not in {"navigation.dynamic_recheck","navigation.dynamic_clear"}:
            return
        plan = report.get("data",{}).get("plan",{})
        stamp = plan.get("dynamic_recheck",{}).get("scan_stamp_ns")
        if type(stamp) is not int or stamp < review["last_native_stamp"] or (
                stamp == review["last_native_stamp"] and code != "navigation.dynamic_clear"):
            return
        review["last_native_stamp"] = stamp
        try:
            proof = self.service(row,CORRIDOR,{"native":plan})
        except (OSError,PluginUnavailable,ValueError):
            review["unverified"] = True
            return
        proof["source"] = report["event_id"]
        if code=="navigation.dynamic_clear" and proof["result"]=="clear":
            row["phase"] = "NAVIGATING"
            active.pop("dynamic_review",None)
            self.recovery_event(row,review,"dynamic_resumed","Agent 核对连续净空证据，原运动操作继续",**proof)
        else:
            if code=="navigation.dynamic_clear":
                review["unverified"] = True
            self.recovery_event(row,review,"dynamic_recheck","Agent 核对当前动态跟踪与通道复查证据",**proof)

    def enter_stationary_review(self,row,active,result,snapshot):
        receipt = self.rover.action_results.get(active["id"]+"/waypoint/1")
        data = receipt.get("data",{}) if receipt else {}
        stop = data.get("stop_evidence",{})
        boot = self.gateway_boot(receipt) if receipt else None
        if (not boot or active.get("gateway_boot",boot) != boot
                or type(data.get("odom_stamp_ns")) is not int or stop.get("quiet_samples",0)<3
                or not finite_stop(stop)):
            return False
        last_scan = snapshot["scan_stamp_ns"] if snapshot else 0
        deadline = min(row.get("recovery_deadline", math.inf),
                       (active.get("dynamic_review") or {}).get("deadline", math.inf),
                       time.time() + self.config["clearance_timeout_s"])
        review = dict(operation_id=active["id"],boot=boot,deadline=deadline,
                      static_replan_allowed=(result.state=="FAILED" and receipt["code"]=="navigation.no_safe_path"
                                             and not active.get("dynamic_review") and bool(active.get("continuous"))),
                      goal=active.get("tracking_target") if active.get("continuous") else active["goal"],
                      after_ns=max(data["odom_stamp_ns"],last_scan))
        if active.get("continuous") and (not snapshot or not review["goal"] or
                not .01 <= math.dist(xy(snapshot["pose"]), review["goal"]) <= self.config["max_step"]+.01):
            review["goal"] = None
        row["recovery_deadline"] = deadline
        row.update(recovery=review,status="RUNNING",phase="RECHECKING_CLEARANCE",route_curve=None,path=[])
        self.recovery_event(row,review,"dynamic_hold","原路段已停止，Agent 复查通道后再续跑",
                            reason=receipt["code"],stop_evidence=stop)
        return True

    def verify_scope_health(self, row):
        name = "navigation.public_scope"
        pin = ServiceSnapshot(self.directory).pin(name)
        source = row["floor"].get("scope_identity") or {}
        health = request(pin["endpoint"].rsplit("/",1)[0]+"/health",timeout=.65)
        latest = ServiceSnapshot(self.directory).pin(name)
        if (pin["binding"] != latest["binding"] or source.get("binding") != pin["binding"]
                or not source.get("source_sha256") or health.get("source_sha256") != source["source_sha256"]
                or health.get("version") != source.get("service_version") or health.get("model_failures") is not False):
            raise ValueError("public_scope_health_or_binding_changed")

    def wait_for_scope(self, row, snap, plan, mode, reason, recovery=None):
        existing = row.get("scope_wait")
        if existing:
            existing["reason"] = reason[:180]
            return
        row["scope_wait"] = dict(origin=xy(snap["pose"]),plan=plan,mode=mode,recovery=recovery,reason=reason[:180],
                                 deadline=min(time.time()+45., row["created"]+self.config["timeout_s"]))
        row["phase"] = "WAITING_PUBLIC_SCOPE"
        self.event(row,"public_scope_wait","停在原位等待公共区域判定",reason=reason[:180])

    def start_leg(self, row, snap, plan, mode, recovery=None):
        if not self._agent_motion_permitted(row):
            return
        if issue := self._bound_map_issue(row):
            return self.finish(row, "BLOCKED", "BLOCKED", "派发前点选地图修订已改变", code=issue)
        binding = row.get("entity_binding")
        if binding and (row.get("destination") or {}).get("entity_id") != binding["entity_id"]:
            return self.finish(row, "BLOCKED", "BLOCKED", "派发前目标与点选实体不符", code="entity_binding_mismatch")
        goal = plan["goal"]
        origin = xy(snap["pose"])
        scope_receipt = None
        if row.get("floor") and row["floor"]["policy"].get("scope") == "reachable_public_area":
            if abs(snap["pose"]["speed"]) > .02 or abs(snap["pose"]["yaw_rate"]) > .04:
                return
            self.check_local_goal(origin,goal,snap,row)
            req = survey_floor.public_request(row,snap,origin,goal,self.config["radius"]+.12)
            if row.get("tool_version") == "3.1":
                try:
                    scope_receipt = self.service(row,"navigation.public_scope",req)
                    decision = survey_floor.public_decision(scope_receipt,req)
                    if decision == "unknown":
                        return self.wait_for_scope(row,snap,plan,mode,str(scope_receipt.get("reason",decision)),recovery)
                    binding = row["bindings"]["navigation.public_scope"]
                    source = dict(binding=binding["binding"],service_version=scope_receipt.get("service_version"),
                                  source_sha256=scope_receipt.get("source_sha256"))
                    if (not source["service_version"] or not re.fullmatch("[0-9a-f]{64}",str(source["source_sha256"]))
                            or source != row["floor"].get("scope_identity",source)
                            or scope_receipt.get("valid_until_ns",0) <= snap["ros_now_ns"]):
                        raise ValueError("public_scope_source_or_expiry_changed")
                    if decision == "room_entry":
                        doorway = survey_floor.room_boundary(scope_receipt,req,binding,snap["ros_now_ns"])
                        if doorway:
                            doors = row["floor"].setdefault("room_boundaries",[])
                            if not any(d["room_boundary_xy"] == doorway["room_boundary_xy"] for d in doors):
                                if len(doors) >= 64:
                                    raise ValueError("room_boundary_capacity")
                                doors.append(doorway)
                                row["floor"]["scope_identity"] = source
                                row.pop("scope_wait",None)
                                self.event(row,"measured_room_boundary","发现实测房门边界，重新选择可达路段",
                                           evidence_ref=doorway["evidence_ref"])
                                return
                    if decision != "public":
                        return self.wait_for_scope(row,snap,plan,mode,str(scope_receipt.get("reason",decision)),recovery)
                    row["floor"]["scope_identity"] = source
                    row.pop("scope_wait",None)
                except (OSError,ValueError,KeyError,TypeError,PluginUnavailable) as error:
                    return self.wait_for_scope(row,snap,plan,mode,str(error),recovery)
            else:
                scope_receipt = self.service(row,"navigation.public_scope",req)
                decision = survey_floor.public_decision(scope_receipt,req)
            if row.get("tool_version") != "3.1" and decision != "public":
                reason = scope_receipt.get("reason",decision)
                if reason in ("visual_observation_pending","vision_rate_limited"):
                    if time.time() < row["created"] + self.config["timeout_s"]:
                        row["phase"] = "WAITING_PUBLIC_SCOPE"
                        return
                if mode == "return":
                    row["floor"]["return_blocked"] = reason
                else:
                    row.setdefault("blocked_goals", []).append(list(goal))
                    row["avoid"].append({"center":list(goal),"radius":.15})
                self.event(row,"public_segment_withheld","该路段缺少公共区域通行证据",goal=goal,reason=reason)
                return
        continuous = mode == "navigate" and self.config.get("execution_mode") == "continuous_path"
        points = plan.get("through_points") if continuous else None
        allow_window = bool(self.config.get("allow_live_window", False))
        if continuous:
            global_points = plan.get("global_path",points)
            area = row["area"]
            motion_frame = snap["pose"].get("frame", None if row.get("alignment_target") else "odom")
            prefix_mode = self.config.get("observed_prefix",False)
            extended_bounds = bool(prefix_mode or allow_window or row.get("corridor_graph_mode") or any(abs(b) > 4.01 for b in area))
            if (not isinstance(points, list) or not 2 <= len(points) <= 256 or points[0] != origin
                    or not isinstance(global_points,list) or not 2<=len(global_points)<=256
                    or global_points[:len(points)] != points or global_points[-1] != row["goal"]
                    or not prefix_mode and points[-1] != row["goal"]
                    or not motion_frame or points[1] != goal or plan.get("frame") != motion_frame
                    or snap["grid"]["frame"] != motion_frame or any(not isinstance(p, list) or len(p) != 2
                    or not all(finite(v) for v in p)
                    or not (area[0]<=p[0]<=area[2] and area[1]<=p[1]<=area[3])
                    or not extended_bounds and any(abs(v)>4 for v in p) for p in global_points)):
                raise ValueError("provider_continuous_path_invalid")
            sem_layers = row.get("semantic_layers") or self.config.get("semantic_layers")
            loaded_cell_len = len(grid_cells_view(row["loaded"]))
            sem_validated = (validate_semantic_layers(sem_layers, loaded_cell_len,
                                                      now_ns=snap.get("stamp") if type(snap.get("stamp")) is int else None)
                             if isinstance(sem_layers, dict) else None)
            grid, admitted = route_admission(
                row["loaded"], snap["grid"], row["area"], self.config["radius"], row["avoid"],
                semantic=sem_validated, allow_live_window=allow_window,
            )
            if any(not 1e-7 < math.dist(a,b) <= self.config["max_step"]+1e-8 or not segment_admitted(a,b,grid,admitted)
                   for a,b in zip(points,points[1:])):
                raise ValueError("provider_continuous_path_outside_corridor")
        else:
            self.check_local_goal(origin, goal, snap, row)
        terminal = points[-1] if continuous else goal
        if recovery and "previous_goal" in recovery and (
                time.monotonic() >= recovery.get("proof_valid_until",0) or time.time() >= recovery["deadline"]):
            return
        if mode == "return":
            row["floor"]["return_attempts"] = row["floor"].get("return_attempts",0) + 1
        row["sequence"] += 1
        op = f"{row['id']}/leg/{row['sequence']}"
        row["motion_operation_id"] = op
        row.pop("stop_witness", None)
        phase, event, detail = {
            "frontier":("EXPLORING","frontier_selected","已选出可达的未知边界观察点"),
            "refocus":("RESCAN","alternate_view","已选出不同视角的补扫点"),
            "return":("RETURNING","return_leg","沿当次实测通行图返回固定起点"),
            "navigate":("NAVIGATING","route_planned","已核验整条路线，机体连续跟踪并在终点停靠" if continuous
                        else "从已发布地图生成路径并校验实时净距"),
        }[mode]
        if continuous and self.config.get("observed_prefix"):
            has_relay = bool(row.get("relay_queue"))
            detail = ("本次观测已覆盖余下路线，连续跟踪至目的地并核验停稳"
                      if terminal == row["goal"] and not has_relay else
                      "全局长程路线已就绪，沿当前走廊实时激光确认的路段行驶并滚动接力")
        row.update(phase=phase, frontier=plan.get("frontier") or goal, path=points if continuous else plan.get("path",[]),
                   route_curve=plan.get("route_curve") if plan.get("frame")==snap["grid"]["frame"] else None,
                   active=dict(id=op, goal=terminal, mode=mode, estimated=row["coverage"]["known"],
                               continuous=continuous, tracking_target=goal, start_pose=origin, started=time.time()))
        if recovery:
            row.pop("recovery",None)
            row.pop("recovery_deadline",None)
        if scope_receipt:
            row["active"]["public_scope"] = {k:scope_receipt[k] for k in
                ("operation_id","path_xy","path_sha256","frame","epoch_ns","evidence_ref","valid_until_ns")}
        t_mo = _active_t_map_odom(snap, row)
        t_om = t_mo.inverse()
        full_global = (
            [
                *global_points,
                *[
                    ([round(v, 4) for v in t_om.apply_point(item.get("map_goal") or item["goal"])]
                     if not t_mo.is_identity() else item["goal"])
                    for item in (row.get("relay_queue") or [])
                ],
            ]
            if continuous else []
        )
        self.event(row,event,detail,goal=terminal, operation_id=op, view_yaw_rad=plan.get("view_yaw_rad"),
                   reason=plan["reason"], covered=row["coverage"]["known"],
                   **({"semantic_goal":row["goal"],"admitted_endpoint":terminal,
                       "admitted_points":len(points),"global_points":len(full_global),
                       "surface":row.get("current_surface","paved")}
                      if continuous and self.config.get("observed_prefix") else {}),
                   **({"clearance_proof":recovery["proof"]} if recovery else {}),
                   binding=row["bindings"][ROUTE if mode in ("navigate", "return") else FRONTIER]["binding"])
        if recovery and "previous_goal" in recovery and (
                time.monotonic() >= recovery["proof_valid_until"] or time.time() >= recovery["deadline"]):
            row.update(active=None,path=[],frontier=None,recovery=recovery,recovery_deadline=recovery["deadline"],
                       phase="RECHECKING_CLEARANCE")
            self.recovery_event(row,recovery,"dynamic_recheck","派发前通行凭证已过期，等待新观测",
                                reason="proof_expired_before_dispatch",unused_operation_id=op)
            return
        reply = self.rover.dispatch_path(op,points) if continuous else self.rover.dispatch(op,goal)
        if reply.accepted and recovery:
            self.recovery_event(row,recovery,"dynamic_resumed","机体已接纳复查后的路线，沿原任务和地图续跑",
                                next_operation_id=op,**recovery["proof"])
        if reply.accepted and continuous:
            row["last_navigation_path"] = dict(frame=plan["frame"], operation_id=op, points=points)
            reference = dict(frame=plan["frame"], operation_id=op, points=full_global, map_ref=row["map_ref"])
            row["global_path"] = reference
            row.setdefault("initial_global_path",reference)
            self.save()
        if not reply.accepted:
            row.update(active=None, stagnant=row["stagnant"]+1)
            if recovery:
                recovery["after_ns"] = snap["scan_stamp_ns"]
                row.update(recovery=recovery,recovery_deadline=recovery["deadline"],phase="RECHECKING_CLEARANCE")
            self.event(row,"motion_rejected","机体拒绝本段移动", operation_id=op, reason=reply.detail)
            self.next_tick = time.monotonic()+1

    def check_local_goal(self, origin, goal, snap, row):
        x0,y0,x1,y1 = row["area"]
        extended_bounds = bool(
            self.config.get("observed_prefix")
            or self.config.get("allow_live_window")
            or row.get("corridor_graph_mode")
            or any(abs(b) > 4.01 for b in (x0, y0, x1, y1))
        )
        if (not isinstance(goal,list) or len(goal)!=2
                or not all(math.isfinite(v) and (extended_bounds or abs(v) <= 4) for v in goal)
                or not x0 <= goal[0] <= x1 or not y0 <= goal[1] <= y1
                or not .08 <= math.dist(origin,goal) <= self.config["max_step"]+.01):
            raise ValueError("provider_goal_out_of_envelope")
        grid = Grid(snap["grid"])
        safe, _ = clearance_mask(grid, self.config["radius"])
        count = math.ceil(math.dist(origin,goal)/(grid.resolution/4))
        for step in range(count+1):
            p = [a+(b-a)*step/count for a,b in zip(origin,goal)]
            if row.get("floor") and any(math.dist(p, region["center"]) <= self.config["radius"] + region["radius"]
                                        for region in row["floor"]["policy"]["keepouts"]):
                raise ValueError("floor_segment_inside_keepout")
            index = grid.index(p)
            if index < 0 or not safe[index]:
                raise ValueError("provider_segment_not_clear_in_local_snapshot")

    def reconcile(self, row, reason="", cancel=False, observation_issue=None):
        active = row["active"]
        if active is None:
            return
        op = active["id"]
        for report in list(self.rover.motion_events):
            code, ident = report.get("code",""), report.get("event_id")
            if not ident or report.get("module")!="edge.gateway" or report["operation_id"]!=op+"/waypoint/1":
                continue
            boot = self.gateway_boot(report)
            if not boot:
                continue
            if active.setdefault("gateway_boot",boot) != boot or (
                    self.config.get("clearance_timeout_s") and active["mode"]=="navigate" and
                    row.setdefault("gateway_boot_id",boot) != boot):
                active["boot_changed"] = True
                continue
            number = ident.rpartition("-")[2]
            if not number.isdecimal() or int(number)<=active.get("last_gateway_seq",0):
                continue
            active["last_gateway_seq"] = int(number)
            if report.get("kind") == "navigation.local_plan":
                data = report.get("data")
                plan = data.get("plan") if isinstance(data, dict) else None
                target = plan.get("tracking_target_xy") if isinstance(plan, dict) else None
                if active.get("continuous") and isinstance(target, list) and len(target)==2 and all(finite(v) for v in target):
                    active["tracking_target"] = target
                    row["frontier"] = target
                if (isinstance(plan, dict) and isinstance(plan.get("tracking_mode"), str)
                        and all(type(plan.get(key)) in (int, float) and math.isfinite(plan[key])
                                for key in ("linear_mps", "angular_radps", "curvature_per_m"))):
                    active["tracking"] = dict(received=time.time(), mode=plan["tracking_mode"],
                                              speed=plan["linear_mps"], yaw_rate=plan["angular_radps"],
                                              curvature=plan["curvature_per_m"], event_id=ident)
                else:
                    active.pop("tracking", None)
            self.monitor_native(row,active,report)
            labels = {"navigation.dynamic_yield":"动态避障策略请求停车等待",
                      "navigation.dynamic_clear":"动态避障策略确认可继续",
                      "navigation.path_blocked":"机体检测到前方通行净距不足",
                      "navigation.local_avoid":"机体选择局部绕行轨迹"}
            if code in labels and code not in active.get("reported", []):
                active.setdefault("reported",[]).append(code)
                self.event(row, "obstacle", labels[code], operation_id=op, code=code, source=ident,
                           clearance_m=row.get("scan_m"))
        review = active.get("dynamic_review")
        leg_limit = float(self.config.get("leg_timeout_s", 75 if active.get("continuous") else 43))
        if active.get("boot_changed"):
            cancel,reason = True,"网关实例变化，停止并核对原运动"
        elif review and (time.time()>=review["deadline"] or review.get("unverified")):
            cancel,reason = True,"复查期结束或净空回执无法核对，保留停车"
            active["clearance_expired"] = True
        elif not review and time.time()-active["started"] > leg_limit:
            cancel,reason = True,"本段运动超时，按原操作请求停止"
        try:
            if cancel and not active.get("cancel_requested"):
                active["cancel_requested"] = True
                proof = {"observation_issue":observation_issue} if observation_issue else {}
                self.event(row,"stop_requested",reason,operation_id=op,**proof)
                self.rover.stop(op)
            result = self.rover.status(op)
        except (ValueError,TimeoutError,OSError):
            active["query_failures"] = active.get("query_failures",0)+1
            if active["query_failures"]>=3:
                self.finish(row,"RECOVERY_REQUIRED","BLOCKED","原运动结果未知，禁止派发后续动作")
            return
        if not result.found:
            if time.time()-active["started"] > 4:
                self.finish(row, "RECOVERY_REQUIRED", "BLOCKED", "无法核对原运动号")
            return
        if result.state not in CORE_TERMINAL:
            return
        if result.state == "RECOVERY_REQUIRED":
            return self.finish(row,"RECOVERY_REQUIRED","BLOCKED","机体未核验停止，保留原操作")
        if row.get("monitor_agent") and (active.get("agent_hold") or result.state == "SUCCEEDED"):
            receipt = getattr(self.rover, "action_results", {}).get(op + "/waypoint/1") or {}
            data = receipt.get("data") or {}
            stop = data.get("stop_evidence") or {}
            stamp = data.get("odom_stamp_ns")
            if (receipt.get("operation_id") != op + "/waypoint/1" or receipt.get("module") != "edge.gateway"
                    or receipt.get("kind") != "action.result" or not self.gateway_boot(receipt)
                    or active.get("boot_changed") or receipt.get("code") == "navigation.stop_unconfirmed"
                    or not receipt.get("code") or (result.state == "SUCCEEDED" and receipt["code"] != "navigation.arrived")
                    or receipt.get("mission_id") != op
                    or type(stamp) is not int or stamp <= 0 or not finite_stop(stop)
                    or type(stop.get("quiet_samples")) is not int or stop["quiet_samples"] < 3
                    or type(stop.get("accepted_samples")) is not int or stop["accepted_samples"] < stop["quiet_samples"]
                    or stop.get("authority_released") is False):
                if time.time() - active.setdefault("terminal_seen", time.time()) < 2:
                    return
                return self.finish(row,"RECOVERY_REQUIRED","BLOCKED","原网关操作的停稳见证不完整")
            row["stop_witness"] = dict(verified=True, source="edge.gateway", operation_id=op,
                gateway_operation_id=receipt["operation_id"], event_id=receipt["event_id"], stamp_ns=str(stamp),
                tool_operation_id=row["operation_id"], task_id=row["task_id"], core_state=result.state,
                **{k:stop[k] for k in ("quiet_samples", "quiet_acquisition_ms", "quiet_arrival_ms",
                                        "last_linear_mps", "last_angular_rad_s")})
            if active.get("agent_hold"):
                row.update(active=None, frontier=None, phase="AGENT_HOLD")
                self.event(row,"agent_hold_stopped","原动作已核验停稳",stop_witness=row["stop_witness"])
                return
        recovering_nav = self.config.get("clearance_timeout_s") and active["mode"]=="navigate"
        if active.get("boot_changed"):
            return self.finish(row,"RECOVERY_REQUIRED","BLOCKED","原动作跨网关实例，需独立对账")
        if recovering_nav and (review or active.get("clearance_expired") or result.state=="FAILED"):
            receipt = self.rover.action_results.get(op+"/waypoint/1")
            code = receipt.get("code") if receipt else None
            if receipt is None:
                if time.time()-active.setdefault("terminal_seen",time.time()) < 2:
                    return
                return self.finish(row,"RECOVERY_REQUIRED","BLOCKED","缺少网关停稳见证，保留原操作")
            if active.get("clearance_expired"):
                stop = receipt.get("data",{}).get("stop_evidence",{})
                if not finite_stop(stop) or stop.get("quiet_samples",0)<3:
                    return self.finish(row,"RECOVERY_REQUIRED","BLOCKED","无法核对持续阻塞后的停稳")
                row.update(active=None,frontier=None)
                return self.recovery_blocked(row,review,"通道在复查期内未清空，已按原动作停车")
            if review or code in RECOVERABLE_CODES:
                snap = self.rover.snapshot()
                if not self.enter_stationary_review(row,active,result,snap):
                    return self.finish(row,"RECOVERY_REQUIRED","BLOCKED","原路段停止证据不完整，保留原操作")
                row.update(active=None,frontier=None,retries=0)
                self.save()
                return
        row.update(active=None, frontier=None, retries=0)
        snap = self.rover.snapshot()
        if snap:
            row["resume_after"] = snap["stamp"]
        if (result.state=="SUCCEEDED" and result.verified_count==1 and len(result.evidence)==1
                and math.dist([result.evidence[0].x,result.evidence[0].y],active["goal"]) <= .12):
            row["steps"] += 1
            if active["mode"] == "reloc":
                row["reloc_steps"] = int(row.get("reloc_steps", 0)) + 1
                row["reloc_distance_m"] = round(
                    float(row.get("reloc_distance_m", 0.0))
                    + math.dist(active["start_pose"], [result.evidence[0].x, result.evidence[0].y]),
                    3,
                )
            if active["mode"] == "frontier":
                row["visited"].append(active["goal"])
                gain = self.coverage(snap["grid"],row["area"])["known"]-active["estimated"] if snap else 0
                row["stagnant"] = 0 if gain > 0 else row["stagnant"]+1
            if active["mode"] == "navigate":
                row["navigation_failures"] = 0
                if active.get("continuous") and active["goal"] == row["goal"]:
                    row["terminal_verified"] = op
            self.event(row, "motion_verified", "机体核验本段到点和停稳", operation_id=op,
                       xy=[result.evidence[0].x,result.evidence[0].y], mode=active["mode"])
        elif active.get("cancel_requested"):
            if row.get("floor",{}).get("pause_operation") == op:
                receipt = self.rover.action_results.get(op+"/waypoint/1",{})
                stop = receipt.get("data",{}).get("stop_evidence",{})
                if snap and finite_stop(stop) and stop.get("quiet_samples",0)>=3:
                    row["floor"]["pause_stop_anchor"] = dict(snap["pose"],stamp_ns=snap["pose_stamp_ns"])
                    row["floor"].pop("pause_operation",None)
                    row["phase"] = "SCAN_PAUSED"
                    self.event(row,"scan_paused","原运动操作已停车，等候用户续扫",operation_id=op)
                    return
            self.finish(row, "BLOCKED", "BLOCKED", "原操作已停止，等待恢复观测")
        else:
            if active["mode"] in ("frontier", "reloc"):
                blocked = row.setdefault("blocked_goals", [])
                if all(math.dist(p,active["goal"]) > .10 for p in blocked):
                    row["blocked_goals"] = [*blocked[-7:], active["goal"]]
                if active["mode"] == "reloc":
                    row["reloc_steps"] = int(row.get("reloc_steps", 0)) + 1
            elif active["mode"] == "navigate":
                row["navigation_failures"] = row.get("navigation_failures",0)+1
                last_pose = xy(snap["pose"]) if active.get("continuous") and snap else active["start_pose"]
                row["rejected_nav"] = [*row.get("rejected_nav",[])[-11:],
                                       {"start":last_pose,"goal":active.get("tracking_target",active["goal"])}]
            row["stagnant"] += 1
            self.event(row,"obstacle","本段受阻，已停止并等待新观测", operation_id=op, reason=result.detail,
                       clearance_m=row.get("scan_m"))
            self.next_tick = time.monotonic()+1.3
