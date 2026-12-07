"""Read-only route to a verified map target with live clearance admission."""
import math

from edge_contracts.navigation import NavigationError
from edge_contracts.occupancy import clamp_negative_cells_to_free, finite, grid_cells_view
from edge_contracts.semantic_costmap import conditional_preference_cost, validate_semantic_layers
from exploration.survey_strategy import validate_avoid_regions, xy
from navigation.grid_corridor import route_admission, segment_admitted
from navigation.planner import _shortest_path
from navigation.route_display import rounded_route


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


def route(request):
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
    if margin or (sem is not None and not sem["stale"]):
        if margin:
            gaps = clearance_distances(current, request["published_grid"], preferred,
                                       live_grid=request["live_grid"])
        robot_pref = sem["preferred"][first] if sem is not None and not sem["stale"] else 0.0
        def cost(a,b,length):
            factor = 1.0
            if gaps is not None:
                gap = min(gaps[a],gaps[b])
                factor += 16 * (max(0,preferred-gap)/preferred)**2
            if sem is not None and not sem["stale"]:
                cell_risk = 0.5 * (sem["risk"][a] + sem["risk"][b])
                cell_pref = 0.5 * (sem["preferred"][a] + sem["preferred"][b])
                cell_step = 0.5 * (sem["steppable"][a] + sem["steppable"][b]) if "steppable" in sem else 1.0
                sem_mult = conditional_preference_cost(
                    risk=cell_risk,
                    preferred=cell_pref,
                    robot_preferred=robot_pref,
                    steppable=cell_step,
                    risk_weight=sem["risk_weight"],
                    pref_weight=sem["pref_weight"],
                    steppable_weight=sem.get("steppable_weight", 0.0),
                )
                factor *= sem_mult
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
            sem_active = sem is not None and not sem["stale"]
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
            cells = _shortest_path(first,last,adjacent,current.center,math.dist,edge_cost=cost,max_nodes=4096)
    except NavigationError as error:
        return _with_semantic_meta({"state": "PARTIAL", "reason": error.code})
    full = [start, *cells, goal]
    if mode == "continuous_path":
        points = _smooth_continuous_points(full, current, safe, horizon, rejected, gaps, preferred, departure)
        if len(points) < 2:
            return _with_semantic_meta({"state": "PARTIAL", "reason": "no_safe_continuous_path"})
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
