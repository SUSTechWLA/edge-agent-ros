"""Read-only route to a verified map target with live clearance admission (ROAM + optional Nav2)."""
import json
import math
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from edge_contracts.nav2_planner import (
    NAV2_BACKEND_ID,
    ROAM_BACKEND_ID,
    ROAM_BACKEND_VERSION,
    build_nav2_costmap_2d,
    build_planner_receipt,
    check_planner_capability,
    validate_candidate_path,
    validate_planner_request_context,
    wrap_angle,
)
from edge_contracts.navigation import NavigationError
from edge_contracts.occupancy import Grid, clamp_negative_cells_to_free, clearance_mask, finite, grid_cells_view
from edge_contracts.semantic_costmap import conditional_preference_cost, validate_semantic_layers
from exploration.survey_strategy import validate_avoid_regions, xy
from navigation.ackermann_planner import plan_ackermann_se2
from navigation.grid_corridor import route_admission, segment_admitted
from navigation.planner import _shortest_path
from navigation.route_display import rounded_route

_EXTENDED_KEYS = (
    "planner_backend",
    "planner_id",
    "map_ref",
    "expected_map_revision",
    "localization",
    "vehicle_profile",
    "start_pose",
    "goal_pose",
    "allow_roam_fallback",
    "correlation_id",
)


def clearance_distances(grid, published, preferred, live_grid=None):
    """Lower bound on cell-to-cell gap to known obstacles from either observation."""
    # A two-pass chessboard distance transform leaves unknown and ROI handling to route_admission.
    stride = grid.width + 2
    cap = min(max(grid.width,grid.height)+1, math.ceil(preferred/grid.resolution)+2)
    field = [cap] * (stride*(grid.height+2))
    pub_cells = grid_cells_view(published)
    live_cells_opt = grid_cells_view(live_grid) if live_grid is not None else None
    same_len = len(grid.cells) == len(pub_cells) and (live_cells_opt is None or len(live_cells_opt) == len(grid.cells))
    if same_len:
        live_cells = live_cells_opt if live_cells_opt is not None else grid.cells
        for i, (a,b) in enumerate(zip(live_cells, pub_cells)):
            if a > 0 or b > 0:
                field[(i//grid.width+1)*stride+i%grid.width+1] = 0
    else:
        from edge_contracts.occupancy import Grid as _Grid
        live_obj = _Grid(live_grid) if live_grid is not None else None
        for i, b in enumerate(pub_cells):
            occ = b > 0
            if not occ and live_obj is not None:
                j = live_obj.index(grid.center(i))
                if j >= 0 and live_obj.cells[j] > 0:
                    occ = True
            if occ:
                field[(i//grid.width+1)*stride+i%grid.width+1] = 0
    for y in range(1,grid.height+1):
        for i in range(y*stride+1,(y+1)*stride-1):
            field[i] = min(field[i],1+min(field[i-1],field[i-stride-1],field[i-stride],field[i-stride+1]))
    for y in range(grid.height,0,-1):
        for i in range((y+1)*stride-2,y*stride,-1):
            field[i] = min(field[i],1+min(field[i+1],field[i+stride-1],field[i+stride],field[i+stride+1]))
    return [max(0,field[(i//grid.width+1)*stride+i%grid.width+1]-1)*grid.resolution for i in range(len(grid.cells))]


def adjacent_cells(grid, i, admitted, gaps=None, preferred=0.):
    yield from (j for j in grid.neighbors(i) if admitted(j))
    if gaps is None:
        return
    width = grid.width
    x,y = i%width,i//width
    for dx,dy in ((-1,-1),(-1,1),(1,-1),(1,1)):
        if not (0<=x+dx<width and 0<=y+dy<grid.height):
            continue
        side_x,side_y = i+dx,i+dy*width
        j = side_y+dx
        # A diagonal touches both side cells. Keep the hard admission and the clearance
        # of the entire edge when connecting centres on opposite sides of that corner.
        if (admitted(j) and admitted(side_x) and admitted(side_y)
                and min(gaps[side_x],gaps[side_y]) >= min(preferred,gaps[i],gaps[j])):
            yield j


def through_points(full, grid, admitted, horizon, rejected, gaps=None, preferred=0., departure=0.):
    """Compress adjacent A* edges within a bounded arc length and a checked chord."""
    points = [full[0]]
    for p in full[1:]:
        if math.dist(points[-1], p) > 1e-7:
            points.append(p)
    points[-1] = full[-1]
    result = points[:1]
    start = 0
    while start < len(points)-1:
        arc = 0.
        candidates = []
        for i in range(start+1, len(points)):
            arc += math.dist(points[i-1], points[i])
            if arc > (2*horizon if start == 0 and departure else horizon) + 1e-8:
                break
            if math.dist(points[start],points[i]) > horizon + 1e-8:
                continue
            if start == 0 and any(math.dist(points[0], r["start"]) <= .20 and
                                  math.dist(points[i], r["goal"]) <= .19 for r in rejected):
                continue
            candidates.append(i)
        end = None
        order = (sorted(candidates,key=lambda i:abs(math.dist(points[0],points[i])-departure))
                 if start==0 and departure else reversed(candidates))
        for i in order:
            check = admitted
            if gaps is not None:
                minimum = min(preferred, *(gaps[grid.index(p)] for p in points[start:i+1]))
                check = lambda j: admitted(j) and gaps[j] >= minimum
            if segment_admitted(points[start], points[i], grid, check):
                end = i
                break
        if end is None or len(result) >= 256:
            return []
        result.append(points[end])
        start = end
    return result


def _smooth_continuous_points(full, grid, admitted, horizon, rejected, gaps=None, preferred=0., departure=0.):
    """Reduce grid-staircase zigzags into collision-checked sweeping curves (<= horizon chords).

    1. Global LOS string-pulling across the A* grid polyline eliminates 45°/90° staircases;
    2. Two-pass collision-verified quadratic corner filleting replaces sharp turn vertices
       with smooth rolling curves (cutting physical skid-steer friction error);
    3. Uniform arc-length resampling keeps every chord strictly within `<= horizon` and
       `<= 256` waypoints while preserving exact start/goal endpoints.
    """
    if departure or rejected or len(full) < 3:
        return through_points(full, grid, admitted, horizon, rejected, gaps, preferred, departure)

    raw = [full[0]]
    for p in full[1:]:
        if math.dist(raw[-1], p) > 1e-7:
            raw.append(p)
    raw[-1] = full[-1]
    if len(raw) < 3:
        return through_points(full, grid, admitted, horizon, rejected, gaps, preferred, departure)

    def _edge_ok(a, b, strict_gaps=True):
        if not segment_admitted(a, b, grid, admitted):
            return False
        if not strict_gaps or gaps is None:
            return True
        ia, ib = grid.index(a), grid.index(b)
        if ia < 0 or ib < 0:
            return False
        min_gap = min(preferred, gaps[ia], gaps[ib])
        return segment_admitted(a, b, grid, lambda j: admitted(j) and gaps[j] >= min_gap - 1e-6)

    # Pass 1: Global LOS string-pulling (removes jagged grid staircases across multi-meter spans)
    pulled = [raw[0]]
    s = 0
    n = len(raw)
    while s < n - 1:
        best = s + 1
        for j in range(n - 1, s + 1, -1):
            if _edge_ok(raw[s], raw[j], strict_gaps=True):
                best = j
                break
        pulled.append(raw[best])
        s = best

    # Pass 2: Two-pass clearance-verified quadratic Bezier corner filleting
    # Pass 2a (trim_cap=4.5 m, 5-pt arc) carves wide sweeping R >= 2.5-3.5 m outdoor turns;
    # Pass 2b (trim_cap=1.4 m, 3-pt polish) softens remaining >14 deg sub-bends with minimal CPU.
    def _toward(p0, p1, dist_m):
        d = math.dist(p0, p1)
        if d <= 1e-9:
            return list(p0)
        t = min(1.0, dist_m / d)
        return [p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t]

    strict_modes = (True, False) if gaps is not None else (False,)
    curved = pulled
    for trim_cap, samples, min_cos in (
        (4.5, (0.0, 0.25, 0.50, 0.75, 1.0), 0.985),
        (1.4, (0.0, 0.50, 1.0), 0.970),
    ):
        if len(curved) < 3:
            break
        nxt = [curved[0]]
        for a, corner, b in zip(curved, curved[1:], curved[2:]):
            da = math.dist(a, corner)
            db = math.dist(corner, b)
            if da < 0.22 or db < 0.22:
                nxt.append(corner)
                continue
            v1x, v1y = (corner[0] - a[0]) / da, (corner[1] - a[1]) / da
            v2x, v2y = (b[0] - corner[0]) / db, (b[1] - corner[1]) / db
            cos_turn = max(-1.0, min(1.0, v1x * v2x + v1y * v2y))
            if cos_turn > min_cos:
                nxt.append(corner)
                continue
            max_trim = min(trim_cap, 0.44 * da, 0.44 * db)
            filleted = False
            for strict_mode in strict_modes:
                trim = max_trim
                while trim >= 0.25:
                    entry = _toward(corner, a, trim)
                    leave = _toward(corner, b, trim)
                    arc_pts = [
                        [
                            (1.0 - t) ** 2 * entry[0] + 2.0 * (1.0 - t) * t * corner[0] + t ** 2 * leave[0],
                            (1.0 - t) ** 2 * entry[1] + 2.0 * (1.0 - t) * t * corner[1] + t ** 2 * leave[1],
                        ]
                        for t in samples
                    ]
                    chain = [nxt[-1], *arc_pts, b]
                    if all(_edge_ok(u, v, strict_gaps=strict_mode) for u, v in zip(chain, chain[1:])):
                        for pt in arc_pts:
                            if math.dist(nxt[-1], pt) > 0.08:
                                nxt.append(pt)
                        filleted = True
                        break
                    trim *= 0.55
                if filleted:
                    break
            if not filleted:
                nxt.append(corner)
        if math.dist(nxt[-1], curved[-1]) > 1e-6:
            nxt.append(curved[-1])
        else:
            nxt[-1] = curved[-1]
        curved = nxt

    # Pass 3: Subdivide chords strictly to <= horizon (with safety margin) and verify every chord
    max_chord = max(0.15, horizon * 0.96)
    resampled = [curved[0]]
    for a, b in zip(curved, curved[1:]):
        dist = math.dist(a, b)
        if dist <= 1e-6:
            continue
        steps = max(1, math.ceil(dist / max_chord))
        for k in range(1, steps + 1):
            t = k / steps
            pt = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t] if k < steps else list(b)
            if math.dist(resampled[-1], pt) > 1e-6:
                resampled.append(pt)
    resampled[0] = list(full[0])
    resampled[-1] = list(full[-1])

    if (2 <= len(resampled) <= 256
            and all(1e-7 < math.dist(a, b) <= horizon + 1e-8 and segment_admitted(a, b, grid, admitted)
                    for a, b in zip(resampled, resampled[1:]))):
        return resampled
    return through_points(full, grid, admitted, horizon, rejected, gaps, preferred, departure)


def _xy_to_se2(points, start_pose, goal_pose):
    if not points:
        return []
    out = []
    n = len(points)
    for i, pt in enumerate(points):
        if len(pt) >= 3:
            out.append([float(pt[0]), float(pt[1]), wrap_angle(float(pt[2]))])
            continue
        if i == 0 and len(start_pose) >= 3:
            ang = float(start_pose[2])
        elif i == n - 1 and len(goal_pose) >= 3:
            ang = float(goal_pose[2])
        elif i + 1 < n:
            ang = math.atan2(points[i + 1][1] - pt[1], points[i + 1][0] - pt[0])
        else:
            ang = math.atan2(pt[1] - points[i - 1][1], pt[0] - points[i - 1][0])
        out.append([float(pt[0]), float(pt[1]), wrap_angle(ang)])
    return out


def _call_nav2_readonly_http(url, payload, timeout_s):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = Request(
        url.rstrip("/") + "/plan",
        data=raw,
        headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=max(0.2, float(timeout_s) + 0.5)) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except TimeoutError:
        return {"ok": False, "error_code": "planner.backend_timeout", "backend_id": NAV2_BACKEND_ID}
    except HTTPError as err:
        try:
            body = json.loads(err.read().decode("utf-8"))
            if isinstance(body, dict) and body.get("error_code"):
                return body
        except Exception:
            pass
        return {"ok": False, "error_code": "planner.backend_unavailable", "backend_id": NAV2_BACKEND_ID}
    except (URLError, OSError, ValueError) as exc:
        if "timed out" in str(exc).lower():
            return {"ok": False, "error_code": "planner.backend_timeout", "backend_id": NAV2_BACKEND_ID}
        return {"ok": False, "error_code": "planner.backend_unavailable", "backend_id": NAV2_BACKEND_ID}


def _compress_candidate_for_horizon(native_poses, grid, safe, horizon, rejected, *, continuous):
    """Subdivide or compress an already-validated candidate path while honoring max_step horizon."""
    xy_pts = [[p[0], p[1]] for p in native_poses]
    if len(xy_pts) < 2:
        return []
    if continuous:
        # Subdivide any chord longer than horizon and ensure <= 256 waypoints
        max_chord = max(0.15, horizon * 0.96)
        dense = [xy_pts[0]]
        for a, b in zip(xy_pts, xy_pts[1:]):
            d = math.dist(a, b)
            if d <= 1e-6:
                continue
            steps = max(1, math.ceil(d / max_chord))
            for k in range(1, steps + 1):
                t = k / steps
                pt = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t] if k < steps else list(b)
                if math.dist(dense[-1], pt) > 1e-6:
                    dense.append(pt)
        if len(dense) > 256:
            # Uniformly stride down while strictly checking segment_admitted
            stride = max(2, math.ceil(len(dense) / 250))
            reduced = dense[::stride]
            if reduced[-1] != dense[-1]:
                reduced.append(dense[-1])
            if all(math.dist(a, b) <= horizon + 1e-6 and segment_admitted(a, b, grid, safe) for a, b in zip(reduced, reduced[1:])):
                dense = reduced
            else:
                dense = through_points(xy_pts, grid, safe, horizon, rejected)
        return dense
    return xy_pts


def _route_extended(request):
    t0 = time.perf_counter()
    env_backend = os.environ.get("EDGE_ROUTE_PLANNER_BACKEND", "roam").strip().lower()
    req = dict(request)
    if "planner_backend" not in req and env_backend in ("roam", "nav2"):
        req["planner_backend"] = env_backend

    try:
        ctx = validate_planner_request_context(req)
    except ValueError as exc:
        code = str(exc)
        receipt = build_planner_receipt(
            backend_id=NAV2_BACKEND_ID if req.get("planner_backend") == "nav2" else ROAM_BACKEND_ID,
            backend_version=ROAM_BACKEND_VERSION,
            planner_id=str(req.get("planner_id") or "default"),
            correlation_id=str(req.get("correlation_id") or ""),
            map_ref=dict(req.get("map_ref") or {}),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            backend_error_code=code,
            vehicle_profile_id=str(
                (req.get("vehicle_profile") or {}).get("profile_id", "lingao_wheeled")
                if isinstance(req.get("vehicle_profile"), dict)
                else (req.get("vehicle_profile") or "lingao_wheeled")
            ),
        )
        return {"state": "PARTIAL", "reason": code, "planner_receipt": receipt}

    prof = ctx["vehicle_profile"]
    start_pose = ctx["start_pose"]
    goal_pose = ctx["goal_pose"]
    allow_window = bool(req.get("allow_live_window", False))
    observed_prefix = bool(req.get("observed_prefix") and req.get("execution_mode") == "continuous_path")
    deferred = validate_avoid_regions(req.get("avoid", []))
    eff_radius = max(float(req["footprint_radius"]), float(prof["footprint_radius_m"]))
    pub_n = int(req["published_grid"]["width"]) * int(req["published_grid"]["height"])
    sem = (
        validate_semantic_layers(req["semantic_layers"], pub_n, now_ns=req.get("stamp_ns"))
        if "semantic_layers" in req and req["semantic_layers"] is not None
        else None
    )
    # Apply profile min_steppable monotonically on top of semantic layer
    if sem is not None and not sem["stale"]:
        sem = {**sem, "min_steppable": max(float(sem.get("min_steppable", 0.0)), float(prof.get("min_steppable", 0.0)))}

    ref_live = clamp_negative_cells_to_free(req["live_grid"]) if observed_prefix else req["live_grid"]
    ref_outside_free = allow_window if observed_prefix else bool(req.get("_outside_live_free", False))
    ref_grid, ref_safe = route_admission(
        req["published_grid"],
        ref_live,
        req["bounds"],
        eff_radius,
        deferred,
        semantic=sem,
        allow_live_window=allow_window,
        outside_live_free=ref_outside_free,
    )

    def _finish_with_observed_prefix(base_res, native_poses, validation, *, backend_id, backend_version,
                                     planner_id, costmap_digest=None, loaded_map_digest=None,
                                     fallback_used=False, fallback_from=None, backend_error_code=None):
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        receipt = build_planner_receipt(
            backend_id=backend_id,
            backend_version=backend_version,
            planner_id=planner_id,
            correlation_id=ctx["correlation_id"],
            map_ref=ctx["map_ref"],
            elapsed_ms=elapsed_ms,
            native_poses=native_poses,
            validation=validation,
            costmap_digest=costmap_digest,
            loaded_map_digest=loaded_map_digest,
            fallback_used=fallback_used,
            fallback_from=fallback_from,
            backend_error_code=backend_error_code,
            vehicle_profile_id=prof["profile_id"],
        )
        if base_res["state"] not in ("WAYPOINT", "COMPLETE"):
            return {**base_res, "planner_receipt": receipt}

        if not observed_prefix:
            return {**base_res, "native_poses": native_poses, "planner_receipt": receipt}

        # Enforce live observed clearance on the dispatchable prefix (global_path kept separate!)
        live_grid_obj, live_safe = route_admission(
            req["published_grid"],
            req["live_grid"],
            req["bounds"],
            eff_radius,
            deferred,
            semantic=sem,
            allow_live_window=allow_window,
            outside_live_free=False,
        )
        if base_res["state"] == "COMPLETE":
            if live_safe(live_grid_obj.index(start_pose[:2])) and live_safe(live_grid_obj.index(goal_pose[:2])):
                return {**base_res, "native_poses": native_poses, "planner_receipt": receipt}
            return {"state": "PARTIAL", "reason": "endpoint_without_live_clearance", "planner_receipt": receipt}

        full_pts = base_res.get("through_points") or base_res.get("path") or []
        prefix = [full_pts[0]] if full_pts else []
        for a, b in zip(full_pts, full_pts[1:]):
            if not segment_admitted(a, b, live_grid_obj, live_safe):
                break
            prefix.append(b)
        if len(prefix) < 2:
            return {
                "state": "PARTIAL",
                "reason": "no_observed_departure",
                "global_path": full_pts,
                "native_poses": native_poses,
                "planner_receipt": receipt,
            }
        return {
            **base_res,
            "through_points": prefix,
            "global_path": full_pts,
            "path": prefix,
            "native_poses": native_poses,
            "route_curve": rounded_route(prefix, live_grid_obj, live_safe),
            "planner_receipt": receipt,
        }

    def _run_roam(*, fallback_used=False, fallback_from=None, backend_error_code=None):
        is_ackermann = not prof["can_rotate_in_place"] or float(prof["min_turning_radius_m"]) > 0.05
        if is_ackermann:
            if not ref_safe(ref_grid.index(start_pose[:2])) or not ref_safe(ref_grid.index(goal_pose[:2])):
                return _finish_with_observed_prefix(
                    {"state": "PARTIAL", "reason": "endpoint_without_clearance"},
                    [],
                    None,
                    backend_id=ROAM_BACKEND_ID,
                    backend_version=ROAM_BACKEND_VERSION,
                    planner_id="roam_ackermann_se2",
                    fallback_used=fallback_used,
                    fallback_from=fallback_from,
                    backend_error_code=backend_error_code,
                )
            if math.dist(start_pose[:2], goal_pose[:2]) <= 0.12 and abs(wrap_angle(start_pose[2] - goal_pose[2])) <= prof["goal_yaw_tolerance_rad"]:
                return _finish_with_observed_prefix(
                    {"state": "COMPLETE", "path": [start_pose[:2]], "reason": "at_target"},
                    [start_pose],
                    None,
                    backend_id=ROAM_BACKEND_ID,
                    backend_version=ROAM_BACKEND_VERSION,
                    planner_id="roam_ackermann_se2",
                    fallback_used=fallback_used,
                    fallback_from=fallback_from,
                    backend_error_code=backend_error_code,
                )
            sem_active = sem is not None and not sem["stale"]
            robot_pref = sem["preferred"][ref_grid.index(start_pose[:2])] if sem_active else 0.5
            def _cell_cost(idx):
                if not sem_active:
                    return 1.0
                return conditional_preference_cost(
                    risk=sem["risk"][idx],
                    preferred=sem["preferred"][idx],
                    robot_preferred=robot_pref,
                    steppable=sem["steppable"][idx] if "steppable" in sem else 1.0,
                    risk_weight=sem["risk_weight"],
                    pref_weight=sem["pref_weight"],
                    steppable_weight=sem.get("steppable_weight", 0.0),
                )
            se2 = plan_ackermann_se2(ref_grid, ref_safe, start_pose, goal_pose, prof, cost_fn=_cell_cost)
            if se2 is None:
                return _finish_with_observed_prefix(
                    {"state": "PARTIAL", "reason": "no_path"},
                    [],
                    None,
                    backend_id=ROAM_BACKEND_ID,
                    backend_version=ROAM_BACKEND_VERSION,
                    planner_id="roam_ackermann_se2",
                    fallback_used=fallback_used,
                    fallback_from=fallback_from,
                    backend_error_code=backend_error_code,
                )
            val = validate_candidate_path(
                se2,
                published_grid=req["published_grid"],
                live_grid=ref_live,
                bounds=req["bounds"],
                vehicle_profile=prof,
                start_pose=start_pose,
                goal_pose=goal_pose,
                avoid=deferred,
                semantic=sem,
                allow_live_window=allow_window,
                outside_live_free=ref_outside_free,
                expected_frame=ref_grid.frame,
                path_frame=ref_grid.frame,
            )
            if not val["admitted"]:
                return _finish_with_observed_prefix(
                    {"state": "PARTIAL", "reason": val["reject_codes"][0]},
                    se2,
                    val,
                    backend_id=ROAM_BACKEND_ID,
                    backend_version=ROAM_BACKEND_VERSION,
                    planner_id="roam_ackermann_se2",
                    fallback_used=fallback_used,
                    fallback_from=fallback_from,
                    backend_error_code=backend_error_code,
                )
            pts = _compress_candidate_for_horizon(
                se2, ref_grid, ref_safe, req["max_step"], req.get("rejected", []),
                continuous=req.get("execution_mode") == "continuous_path",
            )
            res = {
                "state": "WAYPOINT",
                "reason": "roam_ackermann_se2_route",
                "goal": pts[min(1, len(pts) - 1)],
                "through_points": pts,
                "path": pts,
                "global_path": pts,
                "frame": ref_grid.frame,
            }
            return _finish_with_observed_prefix(
                res, se2, val,
                backend_id=ROAM_BACKEND_ID,
                backend_version=ROAM_BACKEND_VERSION,
                planner_id="roam_ackermann_se2",
                fallback_used=fallback_used,
                fallback_from=fallback_from,
                backend_error_code=backend_error_code,
            )

        # Differential / holonomic ROAM path (exact legacy planner)
        roam_req = {
            **req,
            "pose": start_pose[:2],
            "goal": goal_pose[:2],
            "footprint_radius": eff_radius,
            "live_grid": ref_live,
            "_outside_live_free": ref_outside_free,
        }
        if sem is not None:
            roam_req["semantic_layers"] = {**req["semantic_layers"], "min_steppable": sem.get("min_steppable", 0.0)}
        roam_res = plan_route(roam_req)
        pts = roam_res.get("through_points") or roam_res.get("path") or []
        se2 = _xy_to_se2(pts, start_pose, goal_pose)
        val = (
            validate_candidate_path(
                se2,
                published_grid=req["published_grid"],
                live_grid=ref_live,
                bounds=req["bounds"],
                vehicle_profile=prof,
                start_pose=start_pose,
                goal_pose=goal_pose,
                avoid=deferred,
                semantic=sem,
                allow_live_window=allow_window,
                outside_live_free=ref_outside_free,
                expected_frame=ref_grid.frame,
                path_frame=roam_res.get("frame") or ref_grid.frame,
            )
            if roam_res["state"] == "WAYPOINT" and len(se2) >= 2
            else None
        )
        return _finish_with_observed_prefix(
            roam_res,
            se2,
            val,
            backend_id=ROAM_BACKEND_ID,
            backend_version=ROAM_BACKEND_VERSION,
            planner_id="roam_astar",
            fallback_used=fallback_used,
            fallback_from=fallback_from,
            backend_error_code=backend_error_code,
        )

    if ctx["backend"] == "roam":
        return _run_roam()

    # Nav2 read-only backend path
    planner_id = ctx["planner_id"]
    cap_ok, cap_err = check_planner_capability(planner_id, prof)
    if not cap_ok:
        return _finish_with_observed_prefix(
            {"state": "PARTIAL", "reason": cap_err},
            [],
            None,
            backend_id=NAV2_BACKEND_ID,
            backend_version="nav2-readonly",
            planner_id=planner_id,
            backend_error_code=cap_err,
        )

    if not ref_safe(ref_grid.index(start_pose[:2])) or not ref_safe(ref_grid.index(goal_pose[:2])):
        return _finish_with_observed_prefix(
            {"state": "PARTIAL", "reason": "endpoint_without_clearance"},
            [],
            None,
            backend_id=NAV2_BACKEND_ID,
            backend_version="nav2-readonly",
            planner_id=planner_id,
            backend_error_code="endpoint_without_clearance",
        )

    if math.dist(start_pose[:2], goal_pose[:2]) <= 0.085 and (
        not prof["require_goal_yaw"] or abs(wrap_angle(start_pose[2] - goal_pose[2])) <= prof["goal_yaw_tolerance_rad"]
    ):
        return _finish_with_observed_prefix(
            {"state": "COMPLETE", "path": [start_pose[:2]], "reason": "at_target"},
            [start_pose],
            None,
            backend_id=NAV2_BACKEND_ID,
            backend_version="nav2-readonly",
            planner_id=planner_id,
        )

    costmap_2d = build_nav2_costmap_2d(
        req["published_grid"],
        ref_live,
        req["bounds"],
        eff_radius,
        deferred,
        semantic=sem,
        vehicle_profile=prof,
        allow_live_window=allow_window,
        outside_live_free=ref_outside_free,
        map_id=ctx["map_ref"]["id"],
        map_revision=ctx["map_ref"]["revision"],
    )

    nav2_payload = {
        "planner_id": planner_id,
        "start_pose": start_pose,
        "goal_pose": goal_pose,
        "map_ref": ctx["map_ref"],
        "costmap_2d": costmap_2d,
        "vehicle_profile": prof,
        "timeout_s": ctx["timeout_s"],
        "correlation_id": ctx["correlation_id"],
    }

    injected = req.get("_nav2_client")
    nav2_url = str(req.get("nav2_planner_url") or os.environ.get("EDGE_NAV2_PLANNER_URL") or "").strip()
    if callable(injected):
        resp = injected(nav2_payload)
    elif nav2_url:
        resp = _call_nav2_readonly_http(nav2_url, nav2_payload, ctx["timeout_s"])
    else:
        resp = {"ok": False, "error_code": "planner.backend_unavailable", "backend_id": NAV2_BACKEND_ID}

    backend_ver = str((resp or {}).get("backend_version") or "nav2-readonly")
    loaded_map_digest = (resp or {}).get("loaded_map_digest")
    loaded_cm_digest = (resp or {}).get("loaded_costmap_digest")

    def _maybe_fallback(err_code, native_poses=None, validation=None, *, allow_fallback=True):
        if allow_fallback and ctx["allow_roam_fallback"] and not ctx["motion_started"]:
            return _run_roam(
                fallback_used=True,
                fallback_from=NAV2_BACKEND_ID,
                backend_error_code=err_code,
            )
        return _finish_with_observed_prefix(
            {"state": "PARTIAL", "reason": err_code},
            native_poses or [],
            validation,
            backend_id=NAV2_BACKEND_ID,
            backend_version=backend_ver,
            planner_id=planner_id,
            costmap_digest=costmap_2d["costmap_digest"],
            loaded_map_digest=loaded_map_digest,
            backend_error_code=err_code,
        )

    if not isinstance(resp, dict) or not resp.get("ok"):
        err_code = str((resp or {}).get("error_code") or "planner.backend_unavailable")
        # Map digest mismatch or capability errors are safety/contract failures -> do not silently mask if map mismatch
        can_fb = err_code in ("planner.backend_unavailable", "planner.backend_timeout", "planner.goal_rejected")
        return _maybe_fallback(err_code, allow_fallback=can_fb)

    # Strictly verify Nav2's actually loaded map digest matches the published map digest
    if loaded_map_digest != costmap_2d["map_digest"]:
        return _maybe_fallback("planner.map_digest_mismatch", allow_fallback=False)
    if loaded_cm_digest is not None and loaded_cm_digest != costmap_2d["costmap_digest"]:
        return _maybe_fallback("planner.costmap_digest_mismatch", allow_fallback=False)

    native_poses = resp.get("native_poses") or []
    val = validate_candidate_path(
        native_poses,
        published_grid=req["published_grid"],
        live_grid=ref_live,
        bounds=req["bounds"],
        vehicle_profile=prof,
        start_pose=start_pose,
        goal_pose=goal_pose,
        avoid=deferred,
        semantic=sem,
        allow_live_window=allow_window,
        outside_live_free=ref_outside_free,
        expected_frame=ref_grid.frame,
        path_frame=resp.get("frame") or ref_grid.frame,
    )
    if not val["admitted"]:
        err_code = val["reject_codes"][0] if val["reject_codes"] else "planner.candidate_rejected"
        return _maybe_fallback(err_code, native_poses=native_poses, validation=val, allow_fallback=True)

    # Verify every segment under Survey's own route_admission + segment_admitted
    pts = _compress_candidate_for_horizon(
        native_poses,
        ref_grid,
        ref_safe,
        req["max_step"],
        req.get("rejected", []),
        continuous=req.get("execution_mode") == "continuous_path",
    )
    if len(pts) < 2 or not all(segment_admitted(a, b, ref_grid, ref_safe) for a, b in zip(pts, pts[1:])):
        return _maybe_fallback(
            "planner.segment_admission_failed",
            native_poses=native_poses,
            validation=val,
            allow_fallback=True,
        )

    out = {
        "state": "WAYPOINT",
        "reason": "nav2_readonly_route",
        "goal": pts[min(1, len(pts) - 1)],
        "through_points": pts,
        "path": pts,
        "global_path": pts,
        "route_curve": rounded_route(pts, ref_grid, ref_safe),
        "frame": ref_grid.frame,
    }
    return _finish_with_observed_prefix(
        out,
        native_poses,
        val,
        backend_id=NAV2_BACKEND_ID,
        backend_version=backend_ver,
        planner_id=planner_id,
        costmap_digest=costmap_2d["costmap_digest"],
        loaded_map_digest=loaded_map_digest,
    )


# SDD-134: opt-in postprocessing for the legacy ROAM polyline only.
SMOOTHING_PROFILE = "constrained_v1"
SMOOTHING_VERSION = "1.0.2"


def _turns(points):
    headings = [math.atan2(b[1]-a[1], b[0]-a[0]) for a, b in zip(points, points[1:])]
    return [abs(wrap_angle(b-a)) for a, b in zip(headings, headings[1:])]


def _relax_path(points, grid, safe, horizon, request, *, keep_tail=False):
    """Fair a fixed number of knots without reducing the clearance of any original chord."""
    if not 3 <= len(points) <= 256:
        return points
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
    if not all(1e-7 < d <= horizon+1e-8 for d in lengths):
        return points
    turns = _turns(points)
    if not math.radians(1) < max(turns) < math.radians(125):
        return points  # straight, reversal or hairpin
    # Keep the complete last chord(s) used to cut the 18 cm approach checkpoint.
    stop = len(points)-1
    tail = .18 if keep_tail else 0.
    while tail > 0 and stop > 1:
        stop -= 1
        tail -= lengths[stop]
    if stop <= 1:
        return points
    # Rolling windows can have the same size but different origins and resolutions.
    # Measure both layers in their own indices, independent of the capped A* preference.
    layers = [(grid, request["published_grid"], safe)]
    if request["live_grid"] is not request["published_grid"]:
        live = Grid(request["live_grid"])
        clear, _ = clearance_mask(live, request["footprint_radius"])
        layers.append((live, request["live_grid"], clear.__getitem__))

    def floor(a, b, native, allowed, gaps):
        touched = set()
        def visit(i):
            touched.add(i)
            return allowed(i)
        if segment_admitted(a, b, native, visit):
            return min(gaps[i] for i in touched)
        return None

    checks = []
    for native, raw, allowed in layers:
        extent = max(native.width, native.height)*native.resolution
        gaps = clearance_distances(native, raw, extent)
        floors = [floor(a, b, native, allowed, gaps) for a, b in zip(points, points[1:])]
        if None in floors:
            return points
        checks.append((native, allowed, gaps, floors))

    def valid(a, b, index):
        if not 1e-7 < math.dist(a, b) <= horizon+1e-8:
            return False
        for native, allowed, gaps, floors in checks:
            if not segment_admitted(a, b, native, lambda i: allowed(i) and gaps[i] >= floors[index]):
                return False
        return True

    # Normalize by local chord spacing. Moving a sparse knot by the same fraction
    # as a dense arc can introduce large changes in heading per metre near their join.
    min_spacing = min(math.sqrt(a*b) for a, b in zip(lengths, lengths[1:]))
    result = points[:]
    for _ in range(4):
        previous = result[:]
        for i in range(1, stop):
            a, p, b = previous[i-1:i+2]
            # Distance weighting avoids moving nearly straight knots with unequal neighbours.
            left, right = math.dist(a, p), math.dist(p, b)
            delta = [(u-x)*right/(left+right) + (v-x)*left/(left+right) for u, x, v in zip(a, p, b)]
            weight = .48*min(1., min_spacing/math.sqrt(left*right))
            q = [x+weight*dx for x, dx in zip(p, delta)]
            limit = min(.20, .30*min(lengths[i-1:i+1]))
            shift = math.dist(q, points[i])
            if shift > limit:
                q = [x+(y-x)*limit/shift for x, y in zip(points[i], q)]
            if (math.dist(q, p) > 1e-6 and valid(result[i-1], q, i-1) and valid(q, b, i)):
                result[i] = q
        if previous == result:
            break
    after = _turns(result)
    improved = max(after) < max(turns)-1e-8 or sum(after) < sum(turns)-1e-8
    if (not improved or max(after) > max(turns)+1e-9 or sum(after) > sum(turns)+1e-9
            or sum(math.dist(a, b) for a, b in zip(result, result[1:])) > sum(lengths)+1e-9
            or not all(valid(a, b, i) for i, (a, b) in enumerate(zip(result, result[1:])))):
        return points
    return result


def _refine_route(points, request, grid, safe):
    if (os.environ.get("EDGE_SURVEY_PATH_SMOOTHING") != SMOOTHING_PROFILE
            or request.get("rejected") or request.get("departure_lookahead_m")
            or any(k in request for k in _EXTENDED_KEYS)):
        return points  # keep recovery evidence, rejected starts and departure options unchanged
    refined = _relax_path(points, grid, safe, request["max_step"], request,
                          keep_tail=bool(request.get("observed_prefix") and points[-1] == request["goal"]))
    if os.environ.get("EDGE_SURVEY_PATH_AUDIT") == "1":
        # Isolated simulation only. The pair represents planning, not executed motion.
        try:
            print(json.dumps(dict(path_smoothing=SMOOTHING_PROFILE, version=SMOOTHING_VERSION,
                                  original=points, refined=refined), separators=(",", ":")), flush=True)
        except OSError:
            pass
    return refined


def route(request):
    env_backend = os.environ.get("EDGE_ROUTE_PLANNER_BACKEND", "roam").strip().lower()
    if env_backend == "nav2" or any(k in request for k in _EXTENDED_KEYS):
        return _route_extended(request)
    allow_window = bool(request.get("allow_live_window", False))
    if request.get("observed_prefix") and request.get("execution_mode") == "continuous_path":
        live = request["live_grid"]
        # Unobserved live cells carry no evidence for a global route on the published
        # site. Only the independently checked, positively observed prefix is executable.
        reference_layer = clamp_negative_cells_to_free(live)
        reference = plan_route({**request, "live_grid":reference_layer, "_outside_live_free": allow_window})
        if reference["state"] not in ("WAYPOINT","COMPLETE"):
            return reference
        pub_n = int(request["published_grid"]["width"]) * int(request["published_grid"]["height"])
        sem = (validate_semantic_layers(request["semantic_layers"], pub_n, now_ns=request.get("stamp_ns"))
               if "semantic_layers" in request and request["semantic_layers"] is not None else None)
        grid, safe = route_admission(request["published_grid"], live, request["bounds"],
                                     request["footprint_radius"], validate_avoid_regions(request.get("avoid", [])),
                                     semantic=sem, allow_live_window=allow_window, outside_live_free=False)
        if reference["state"] == "COMPLETE":
            if safe(grid.index(request["pose"])) and safe(grid.index(request["goal"])):
                return reference
            return {"state":"PARTIAL","reason":"endpoint_without_live_clearance"}
        full = reference["through_points"]
        prefix = [full[0]]
        for a,b in zip(full, full[1:]):
            if not segment_admitted(a,b,grid,safe):
                break
            prefix.append(b)
        if len(prefix) < 2:
            return {"state":"PARTIAL","reason":"no_observed_departure","global_path":full}
        # Never extend the observed prefix, even if a shorter curve appears possible.
        refined = _refine_route(prefix, request, grid, safe)
        if refined is not prefix:
            full = refined + full[len(prefix):]
            prefix = refined
            reference["goal"] = prefix[1]
        return {**reference,"through_points":prefix,"global_path":full,"path":prefix,
                "route_curve":rounded_route(prefix, grid, safe)}
    return plan_route(request)


def plan_route(request):
    start, goal, bounds = (request[key] for key in ("pose", "goal", "bounds"))
    radius, horizon = request["footprint_radius"], request["max_step"]
    rejected = request.get("rejected", [])
    mode = request.get("execution_mode", "waypoint")
    margin = request.get("clearance_margin_m", 0.)
    departure = request.get("departure_lookahead_m", 0.)
    allow_window = bool(request.get("allow_live_window", False))
    outside_free = bool(request.get("_outside_live_free", False))
    deferred = validate_avoid_regions(request.get("avoid", []))
    if (len(start) != 2 or len(goal) != 2 or len(bounds) != 4 or
            not all(finite(v) for v in (*start, *goal, *bounds, radius, horizon)) or
            not 0 < radius < 1 or not .15 <= horizon <= 1.5 or not finite(margin) or not 0 <= margin <= 3
            or not finite(departure) or not 0 <= departure <= horizon or mode not in ("waypoint","continuous_path")
            or not isinstance(rejected,list) or
            len(rejected)>12 or not all(isinstance(x,dict) and xy(x.get("start")) and xy(x.get("goal")) for x in rejected)):
        raise ValueError("exploration.route_input_invalid")
    sem = None
    if "semantic_layers" in request and request["semantic_layers"] is not None:
        pub_n = int(request["published_grid"]["width"]) * int(request["published_grid"]["height"])
        sem = validate_semantic_layers(request["semantic_layers"], pub_n,
                                       now_ns=request.get("stamp_ns"))
    current, safe = route_admission(request["published_grid"], request["live_grid"], bounds, radius, deferred,
                                    semantic=sem, allow_live_window=allow_window, outside_live_free=outside_free)

    def _with_semantic_meta(payload):
        if sem is None:
            return payload
        return {
            **payload,
            "semantic_prior_stale": sem["stale"],
            "semantic_source_ref": sem["source_ref"],
        }

    first, last = current.index(start), current.index(goal)
    if not safe(first) or not safe(last):
        return _with_semantic_meta({"state": "PARTIAL", "reason": "endpoint_without_clearance"})
    if math.dist(start, goal) <= .085:
        return _with_semantic_meta({"state": "COMPLETE", "path": [start], "reason": "at_target"})
    gaps = None
    preferred = radius + margin + 2*current.resolution
    cost = None
    sem_active = sem is not None and not sem["stale"]
    robot_pref = sem["preferred"][first] if sem_active else 0.0

    def semantic_multiplier(a, b):
        return conditional_preference_cost(
            risk=.5 * (sem["risk"][a] + sem["risk"][b]),
            preferred=.5 * (sem["preferred"][a] + sem["preferred"][b]),
            robot_preferred=robot_pref,
            steppable=.5 * (sem["steppable"][a] + sem["steppable"][b]) if "steppable" in sem else 1.0,
            risk_weight=sem["risk_weight"], pref_weight=sem["pref_weight"],
            steppable_weight=sem.get("steppable_weight", 0.0),
        )

    if margin or sem_active:
        if margin:
            gaps = clearance_distances(current, request["published_grid"], preferred,
                                       live_grid=request["live_grid"])
        def cost(a,b,length):
            factor = 1.0
            if gaps is not None:
                gap = min(gaps[a],gaps[b])
                factor += 16 * (max(0,preferred-gap)/preferred)**2
            if sem_active:
                factor *= semantic_multiplier(a, b)
            return length * factor
    def adjacent(i):
        return adjacent_cells(current,i,safe,gaps if mode=="continuous_path" else None,preferred)
    try:
        from edge_contracts.fast_grid_native import native_astar_grid, native_available
        cells = None
        if native_available():
            safe_mask = getattr(safe, "fast_mask", None)
            if safe_mask is None:
                safe_mask = bytearray(1 if safe(i) else 0 for i in range(current.width * current.height))
            nres = native_astar_grid(
                safe_mask=safe_mask,
                w=current.width,
                h=current.height,
                res=current.resolution,
                start_idx=first,
                goal_idx=last,
                gaps=gaps,
                sem_risk=sem["risk"] if sem_active else None,
                sem_pref=sem["preferred"] if sem_active else None,
                sem_step=sem.get("steppable") if sem_active else None,
                preferred_gap=preferred if gaps is not None else 0.0,
                robot_pref=sem["preferred"][first] if sem_active else 0.0,
                risk_weight=sem["risk_weight"] if sem_active else 4.0,
                pref_weight=sem["pref_weight"] if sem_active else 2.5,
                step_weight=sem.get("steppable_weight", 0.0) if sem_active else 0.0,
                max_nodes=4096,
            )
            if nres is not None:
                rc, idxs = nres
                if rc > 0:
                    cells = [current.center(i) for i in idxs]
                elif rc == 0:
                    raise NavigationError("no_path")
                elif rc == -1:
                    raise NavigationError("search_budget_exceeded")
        if cells is None:
            # Every admitted edge averages its endpoint semantic multipliers.
            cost_floor = (min(semantic_multiplier(i, i) for i in range(current.width * current.height) if safe(i))
                          if sem_active else 1.0)
            def grid_distance(a, b):
                ax, ay = current.local(a)
                bx, by = current.local(b)
                dx, dy = abs(ax - bx), abs(ay - by)
                return (max(dx, dy) + (math.sqrt(2.0) - 1.0) * min(dx, dy)) * current.resolution * cost_floor
            cells = _shortest_path(first, last, adjacent, current.center, grid_distance,
                                   edge_cost=cost, max_nodes=4096, max_expansions=4096)
    except NavigationError as error:
        return _with_semantic_meta({"state": "PARTIAL", "reason": error.code})
    full = [start, *cells, goal]
    if mode == "continuous_path":
        points = _smooth_continuous_points(full, current, safe, horizon, rejected, gaps, preferred, departure)
        if len(points) < 2:
            return _with_semantic_meta({"state": "PARTIAL", "reason": "no_safe_continuous_path"})
        if not request.get("observed_prefix"):
            points = _refine_route(points, request, current, safe)
        result = {"state":"WAYPOINT", "reason":"continuous_map_route", "goal":points[1],
                  "through_points": points, "path": points,
                  "route_curve": rounded_route(points, current, safe),
                  "frame": current.frame}
        if departure and len(points)>2:
            # Alternatives join the same remaining route after the second chord. Both connecting
            # chords must be legal on both maps. The session separately proves observed clearance.
            nominal = current.index(points[1])
            neighbours = list(current.neighbors(nominal))
            if gaps is not None:
                neighbours.sort(key=lambda j:(-gaps[j],math.dist(start,current.center(j))))
            candidates = [points[1]]
            for j in neighbours:
                p = current.center(j)
                if (safe(j) and all(.01 < math.dist(p,q) <= horizon for q in (start,points[2]))
                        and segment_admitted(start,p,current,safe) and segment_admitted(p,points[2],current,safe)):
                    candidates.append(p)
            result["departure_options"] = candidates
        return _with_semantic_meta(result)
    for end in reversed(full[1:]):
        distance = math.dist(start, end)
        if any(math.dist(start,x["start"]) <= .20 and math.dist(end,x["goal"]) <= .19 for x in rejected):
            continue
        if .09 <= distance <= horizon and all(
            safe(current.index([a+(b-a)*offset for a,b in zip(start,end)]))
            for offset in (i / max(1, math.ceil(distance/.02)) for i in range(math.ceil(distance/.02)+1))
        ):
            return _with_semantic_meta({"state": "WAYPOINT", "reason": "map_route_after_local_rejection" if rejected else "published_map_route",
                    "goal": end, "path": full,
                    "route_curve": rounded_route(full, current, safe, retain=(end,)),
                    "frame": current.frame})
    return _with_semantic_meta({"state": "PARTIAL", "reason": "no_safe_local_segment", "path": full})
