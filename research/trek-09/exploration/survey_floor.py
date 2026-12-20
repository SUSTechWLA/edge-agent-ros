"""Evidence for one authorized floor survey, anchored to its observed map epoch."""
import hashlib
import json
import math
import re
from collections import deque
from copy import deepcopy

from edge_contracts.occupancy import Grid, clearance_mask, finite
from edge_contracts.occupancy_windows import OccupancyAccumulator
from exploration.survey_strategy import validate_avoid_regions


def admission(config, row, snap):
    policy = deepcopy(config.get("survey_execution") or config.get("floor_survey"))
    if not isinstance(policy, dict) or policy.get("task_id") != row["task_id"] or policy.get("area") != row["target"]:
        raise ValueError("floor_site_authorization_missing")
    if policy.get("scope") not in ("reachable_public_area","authorized_area"):
        raise ValueError("survey_scope_not_declared")
    frame = policy.get("frame")
    if policy.get("scope") == "reachable_public_area":
        # This bounds the onboard planning workspace. It grants no permission to enter a room.
        radius = config["radius"]
        span = min(config["max_goals"] * config["max_step"], 240 * snap["grid"]["resolution"])
        x,y = snap["pose"]["x"],snap["pose"]["y"]
        policy.setdefault("bounds", [x-span,y-span,x+span,y+span])
        policy.setdefault("keepouts", [])
        policy.setdefault("minimum_excursion_m", max(4., 8*radius))
        policy.setdefault("minimum_loop_area_m2", max(4., (8*radius)**2))
    bounds = policy.get("bounds")
    if (not isinstance(frame, str) or not frame.strip() or
            not isinstance(bounds, list) or len(bounds) != 4 or not all(map(finite, bounds)) or
            not bounds[0] < bounds[2] or not bounds[1] < bounds[3] or
            any(not finite(policy.get(k)) or policy[k] <= 0 for k in ("minimum_excursion_m", "minimum_loop_area_m2"))):
        raise ValueError("invalid_floor_survey_policy")
    keepouts = validate_avoid_regions(policy.get("keepouts"))
    x, y = snap["pose"]["x"], snap["pose"]["y"]
    radius = config["radius"]
    if (not bounds[0]+radius <= x <= bounds[2]-radius or not bounds[1]+radius <= y <= bounds[3]-radius or
            any(math.dist((x, y), r["center"]) <= r["radius"]+radius for r in keepouts)):
        raise ValueError("floor_start_outside_permitted_region")
    if ((config.get("calibration_provenance") or {}).get("source") != "verified_calibration_receipt" or
            not config.get("calibration_id") or config["calibration_id"] == "uncalibrated"):
        raise ValueError("verified_floor_calibration_required")
    if not isinstance(policy.get("source_node"), str) or not policy["source_node"].startswith("/"):
        raise ValueError("floor_common_map_pose_owner_required")
    if abs(snap["pose"]["speed"]) > .02 or abs(snap["pose"]["yaw_rate"]) > .04:
        raise ValueError("floor_stationary_start_required")
    coverage(snap["grid"], policy)
    proof = dict(policy=deepcopy(policy), frame=frame, grid_publisher=snap.get("map_source"),
                 pose_publisher=snap.get("pose_source"), calibration_id=config["calibration_id"],
                 robot_id=config["robot_id"], radius_m=radius, environment=config["environment"],
                 clock_domain=snap.get("clock_domain"), track=[],
                 admission_pose=dict(snap["pose"], stamp_ns=snap.get("pose_header_ns")))
    if row.get("tool_version") == "3.3.0" and policy["scope"] == "reachable_public_area":
        proof["confirm_occupied_exits"] = True
    verify_source(proof, snap)
    return proof


def verify_source(proof, snap):
    now = snap.get("ros_now_ns",0)
    if (type(now) is not int or now <= 0 or not proof["grid_publisher"] or not proof["pose_publisher"] or
            not proof["clock_domain"] or snap.get("clock_domain") != proof["clock_domain"] or
            snap.get("map_source") != proof["grid_publisher"] or snap.get("pose_source") != proof["pose_publisher"] or
            snap.get("map_owner") != proof["policy"]["source_node"] or snap.get("pose_owner") != proof["policy"]["source_node"] or
            snap["grid"]["frame"] != proof["frame"] or snap["pose"].get("frame") != proof["frame"] or
            not isinstance(snap.get("map_epoch_ns"), int) or snap["map_epoch_ns"] <= 0 or
            ("epoch_ns" in proof and snap["map_epoch_ns"] != proof["epoch_ns"]) or
            snap.get("map_header_ns", 0) <= 0 or snap.get("pose_header_ns", 0) <= 0 or
            not all(-200_000_000 <= now-t <= 1_400_000_000 for t in (snap.get("map_header_ns",0),snap.get("pose_header_ns",0))) or
            snap.get("map_header_ns") != snap["stamp"] or snap.get("pose_header_ns") != snap.get("pose_stamp_ns")):
        raise ValueError("floor_map_or_pose_source_changed")


def observe(row, snap, accumulator):
    floor = row["floor"]
    verify_source(floor, snap)
    identity = dict(environment=floor["environment"], robot_id=floor["robot_id"], map_id=row["id"],
                    epoch=str(floor["epoch_ns"]), clock_domain=floor["clock_domain"], calibration_id=floor["calibration_id"])
    if snap["pose_header_ns"] <= floor["epoch_ns"]:
        raise ValueError("floor_pose_before_epoch")
    pose = snap["pose"]
    stamp = snap["pose_header_ns"]
    xyz = [pose["x"], pose["y"]]
    x0, y0, x1, y1 = floor["policy"]["bounds"]
    radius = floor["radius_m"]
    if (not x0+radius <= xyz[0] <= x1-radius or not y0+radius <= xyz[1] <= y1-radius or
            any(math.dist(xyz,r["center"]) <= radius+r["radius"] for r in floor["policy"]["keepouts"])):
        raise ValueError("floor_observed_pose_outside_authorization")
    track = floor["track"]
    if stamp < floor.get("last_pose_ns", 0):
        raise ValueError("floor_pose_clock_rewind")
    if floor.get("last_pose_ns") and stamp-floor["last_pose_ns"] > 1_400_000_000:
        raise ValueError("floor_pose_history_gap")
    if not track:
        if math.dist(xyz, (floor["admission_pose"]["x"], floor["admission_pose"]["y"])) > .02:
            raise ValueError("floor_start_moved_during_reset")
        row["initial_pose"] = dict(pose, stamp_ns=stamp)
        floor["farthest"] = [stamp, *xyz]
    if not track or math.dist(xyz, track[-1][1:]) >= .025:
        if len(track) >= 8000:
            raise ValueError("floor_measured_trail_capacity")
        track.append([stamp, *xyz])
        if math.dist(xyz, track[0][1:]) > math.dist(floor["farthest"][1:], track[0][1:]):
            floor["farthest"] = track[-1]
    floor["last_pose_ns"] = stamp
    if accumulator is None:
        if "last_grid_ns" in floor:
            accumulator = OccupancyAccumulator.from_snapshot(row["grid"], identity=identity, stamp_ns=floor["last_grid_ns"],
                                                             last_input_digest=floor["last_input_digest"])
        else:
            accumulator = OccupancyAccumulator(identity)
    previous = accumulator.last_stamp_ns
    accumulator.update(snap["grid"], stamp_ns=snap["stamp"], identity=identity)
    if accumulator.last_stamp_ns != previous:
        row["grid"] = accumulator.snapshot()
        floor.update(last_grid_ns=accumulator.last_stamp_ns, last_input_digest=accumulator.last_input_digest)
    return accumulator


def coverage(raw, policy):
    grid = Grid(raw)
    x0, y0, x1, y1 = policy["bounds"]
    corners = [grid.local(p) for p in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
    ix0, iy0 = (math.floor(min(p[k] for p in corners)) for k in (0, 1))
    ix1, iy1 = (math.ceil(max(p[k] for p in corners)) for k in (0, 1))
    if (ix1-ix0)*(iy1-iy0) > 262144:
        raise ValueError("floor_coverage_capacity")
    total = known = 0
    for iy in range(iy0, iy1):
        for ix in range(ix0, ix1):
            u, v = (ix+.5)*grid.resolution, (iy+.5)*grid.resolution
            x, y = grid.ox + u*grid.c-v*grid.s, grid.oy + u*grid.s+v*grid.c
            if not (x0 <= x <= x1 and y0 <= y <= y1) or any(
                    math.dist((x,y), r["center"]) <= r["radius"] for r in policy["keepouts"]):
                continue
            total += 1
            if 0 <= ix < grid.width and 0 <= iy < grid.height and grid.cells[iy*grid.width+ix] >= 0:
                known += 1
    if total == 0:
        raise ValueError("floor_empty_coverage_region")
    return dict(known=known, total=total, unknown=total-known)


def stop_receipt(floor, pose_samples, now_ns, *, hold_position=None):
    start = floor["track"][0][1:] if hold_position is None else hold_position
    after = floor["return_start_ns"] if hold_position is None else floor["return_hold_after_ns"]
    tolerance = .12 if hold_position is None else .02
    quiet = []
    for sample in pose_samples:
        stamp = sample["stamp_ns"]
        if not after < stamp <= now_ns or now_ns-stamp > 800_000_000:
            continue
        if (sample.get("frame") != floor["frame"] or sample.get("publisher_id") != floor["pose_publisher"] or
                not all(finite(sample.get(k)) for k in ("x", "y", "speed", "yaw_rate")) or
                math.dist(start, (sample["x"], sample["y"])) > tolerance or
                abs(sample["speed"]) > .02 or abs(sample["yaw_rate"]) > .04 or
                (quiet and (stamp <= quiet[-1]["stamp_ns"] or stamp-quiet[-1]["stamp_ns"] > 250_000_000 or
                            math.dist((sample["x"], sample["y"]), (quiet[0]["x"], quiet[0]["y"])) > .02))):
            quiet.clear()
            continue
        quiet.append(sample)
    if (len(quiet) < 3 or quiet[-1]["stamp_ns"] != now_ns or
            now_ns-quiet[0]["stamp_ns"] < 240_000_000):
        return None
    return dict(samples=len(quiet), first_stamp_ns=quiet[0]["stamp_ns"], last_stamp_ns=now_ns,
                error_m=math.dist(start, [quiet[-1]["x"], quiet[-1]["y"]]),
                max_linear_mps=max(abs(p["speed"]) for p in quiet),
                max_angular_rad_s=max(abs(p["yaw_rate"]) for p in quiet))


def loop_evidence(floor, grid_data, final):
    track = floor["track"]
    start = track[0][1:]
    points = [s[1:] for s in track] + [final]
    # Shift to the start to keep the signed area accurate in large world coordinates.
    offsets = [(x-start[0], y-start[1]) for x, y in points]
    area = abs(sum(a*d-b*c for (a,b),(c,d) in zip(offsets, offsets[1:]))) / 2
    excursion = math.dist(start, floor["farthest"][1:])
    grid = Grid(grid_data)
    cells = [grid.index(xy) for xy in (start, floor["farthest"][1:], final)]
    known = all(i >= 0 and grid.cells[i] >= 0 for i in cells)
    return dict(max_excursion_m=excursion, enclosed_area_m2=area, farthest=floor["farthest"],
                route_cells_observed=known, measured_samples=len(track),
                track_sha256=hashlib.sha256(json.dumps(track, allow_nan=False, separators=(",", ":")).encode()).hexdigest(),
                loop_observed=(known and excursion >= floor["policy"]["minimum_excursion_m"]
                               and area >= floor["policy"]["minimum_loop_area_m2"]))


def public_request(row, snap, origin, goal, radius):
    floor = row["floor"]
    path = [origin,goal]
    return dict(schema_version=1,task_id=row["task_id"],operation_id=f"{row['id']}/leg/{row['sequence']+1}",
                robot_id=floor["robot_id"],calibration_id=floor["calibration_id"],frame=floor["frame"],
                epoch_ns=floor["epoch_ns"],pose_source=floor["pose_publisher"],map_source=floor["grid_publisher"],
                pose_stamp_ns=snap["pose_stamp_ns"],grid_stamp_ns=snap["stamp"],pose_xy=origin,goal_xy=goal,
                footprint_radius_m=radius,path_xy=path,
                path_sha256=hashlib.sha256(json.dumps(path,allow_nan=False,separators=(",",":")).encode()).hexdigest())


def public_decision(reply, request):
    if not isinstance(reply, dict) or any(reply.get(k)!=v for k,v in request.items()):
        raise ValueError("public_segment_reply_binding_mismatch")
    decision = reply.get("decision")
    if decision not in ("public","room_entry","unknown"):
        raise ValueError("public_segment_decision_missing")
    if decision == "public":
        digest, until = reply.get("evidence_ref"),reply.get("valid_until_ns")
        if (not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest)
                or type(until) is not int or until <= max(request["pose_stamp_ns"],request["grid_stamp_ns"])):
            raise ValueError("public_segment_evidence_missing_or_expired")
    return decision


def within_public_segment(proof, snap):
    if not snap or snap["pose_stamp_ns"] > proof["valid_until_ns"]:
        return False
    a,b = proof["path_xy"]
    x,y = snap["pose"]["x"],snap["pose"]["y"]
    dx,dy = b[0]-a[0],b[1]-a[1]
    norm = dx*dx+dy*dy
    if norm <= 0:
        return False
    t = max(0.,min(1.,((x-a[0])*dx+(y-a[1])*dy)/norm))
    return math.hypot(x-a[0]-t*dx,y-a[1]-t*dy) <= .12


def _crossed(a, b, c, d):
    if any(max(a[k], b[k]) < min(c[k], d[k]) or max(c[k], d[k]) < min(a[k], b[k]) for k in (0, 1)):
        return False
    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])
    return side(a,b,c)*side(a,b,d) <= 0 and side(c,d,a)*side(c,d,b) <= 0


def room_boundary(reply, request, binding, now_ns):
    if public_decision(reply, request) != "room_entry" or reply.get("reason") != "path_intersects_doorway":
        return None
    line = reply.get("room_boundary_xy")
    if (not binding or not binding.get("binding") or not reply.get("service_version") or
            not all(re.fullmatch("[0-9a-f]{64}", str(reply.get(k))) for k in
                    ("evidence_ref","source_sha256","room_boundary_ref")) or
            type(reply.get("valid_until_ns")) is not int or reply["valid_until_ns"] <= max(
                now_ns,request["pose_stamp_ns"],request["grid_stamp_ns"]) or
            not isinstance(line, list) or len(line)!=2 or
            not all(isinstance(p,list) and len(p)==2 and all(map(finite,p)) for p in line) or
            not .45 <= math.dist(*line) <= 4.):
        raise ValueError("room_boundary_evidence_missing_or_expired")
    a,b = request["path_xy"]
    c,d = line
    if not _crossed(a,b,c,d) and min(_distance_to_segment(*triple) for triple in
            ((a,c,d),(b,c,d),(c,a,b),(d,a,b))) > request["footprint_radius_m"] + .1:
        raise ValueError("room_boundary_outside_swept_path")
    return {"binding":dict(binding), **{k:reply[k] for k in ("room_boundary_xy","room_boundary_ref","evidence_ref",
        "source_sha256","service_version","epoch_ns","frame","map_source","pose_source","task_id","path_sha256")}}


def exit_cell(point):
    """Identity only. Coordinates remain in the authorized floor frame."""
    if not isinstance(point, (list, tuple)) or len(point) != 2 or not all(map(finite, point)):
        raise ValueError("invalid_frontier_exit")
    return tuple(math.floor(x * 10 + .5) for x in point)


def exit_held(floor, target):
    key = exit_cell(target)
    return any(exit_cell(slot["exit"]) == key for slot in floor.get("exit_holds", ()))


def _distance_to_segment(point, start, goal):
    dx, dy = goal[0] - start[0], goal[1] - start[1]
    x, y = point[0] - start[0], point[1] - start[1]
    norm = dx*dx + dy*dy
    t = min(1., max(0., (x*dx + y*dy) / norm)) if norm else 0.
    return math.hypot(x - dx*t, y - dy*t)


def _occupied_center(grid, slot, radius, anchor):
    """Only measured cell centers in the swept disk. Never count inflated or unknown cells."""
    start, goal = slot["start"], slot["goal"]
    a, b = grid.local(start), grid.local(goal)
    pad = radius / grid.resolution
    columns = range(max(0, math.floor(min(a[0], b[0]) - pad)),
                    min(grid.width, math.ceil(max(a[0], b[0]) + pad)))
    rows = range(max(0, math.floor(min(a[1], b[1]) - pad)),
                 min(grid.height, math.ceil(max(a[1], b[1]) + pad)))
    best = None
    nearest = math.inf
    for y in rows:
        for x in columns:
            index = y * grid.width + x
            if grid.cells[index] != 100:
                continue
            center = grid.center(index)
            distance = math.dist(center, anchor or start)
            if distance < nearest and _distance_to_segment(center, start, goal) <= radius:
                best, nearest = center, distance
    return best


def _observe_obstruction(floor, slot, snap, grid):
    """A candidate must stay near the first hit, not chain across a moving obstacle."""
    previous = slot.pop("candidate", None)
    stamp, pose_stamp = slot["stamp"], slot["pose_stamp"]
    pose = snap["pose"]
    if (not all(finite(pose.get(k)) for k in ("x", "y", "speed", "yaw_rate"))
            or abs(pose["speed"]) > .02 or abs(pose["yaw_rate"]) > .04
            or type(stamp) is not int or type(pose_stamp) is not int
            or min(stamp, pose_stamp) <= floor["epoch_ns"]):
        return
    here = [pose["x"], pose["y"]]
    anchor = previous["center"] if previous else None
    hit = _occupied_center(grid, slot, floor["radius_m"], anchor)
    if hit is None:
        return
    if not previous or math.dist(hit, anchor) > .1 or math.dist(here, previous["pose"]) > .02:
        previous = dict(center=hit, pose=here, first_map_ns=stamp, first_pose_ns=pose_stamp, count=0)
    previous["count"] += 1
    if previous["count"] >= 3 and min(stamp - previous["first_map_ns"],
                                       pose_stamp - previous["first_pose_ns"]) >= 500_000_000:
        slot["obstruction"] = previous
    else:
        slot["candidate"] = previous


def unscanned_exits(floor):
    """Bounded public progress detail without mutable references to the session journal."""
    return [dict(xy=list(slot["exit"]), reason="repeated_occupancy",
                 occupied_xy=list(slot["obstruction"]["center"]))
            if "obstruction" in slot else dict(xy=list(slot["exit"]), reason="unresolved_clearance")
            for slot in floor.get("exit_holds", ())]


def task_keepouts(floor):
    """Temporary route input only. Excludes both publication and the coverage denominator."""
    if not floor.get("confirm_occupied_exits"):
        return []
    return [dict(center=list(slot["obstruction"]["center"]), radius=.1)
            for slot in floor.get("exit_holds", ()) if "obstruction" in slot]


def task_blocks(floor, start, goal, target=None):
    for region in task_keepouts(floor):
        radius = floor["radius_m"] + region["radius"]
        if _distance_to_segment(region["center"], start, goal) <= radius:
            return True
        if target is not None and math.dist(region["center"], target) <= radius:
            return True
    return False


def defer_exit(floor, snap, target, origin, goal):
    """Reserve one entry per outlet, not one per vantage or approach."""
    verify_source(floor, snap)
    holds = floor.setdefault("exit_holds", [])
    if exit_held(floor, target):
        return True
    if len(holds) >= 16:
        return False
    holds.append(dict(exit=list(target), start=list(origin), goal=list(goal),
                      stamp=snap["map_header_ns"], pose_stamp=snap["pose_header_ns"], clear=0))
    if floor.get("confirm_occupied_exits"):
        _observe_obstruction(floor, holds[-1], snap, Grid(snap["grid"]))
    return True


def refresh_exits(floor, snap):
    """Re-open for planning only. Require three distinct live footprint checks."""
    holds = floor.get("exit_holds")
    if not holds:
        return []
    verify_source(floor, snap)
    stamp, pose_stamp = snap["map_header_ns"], snap["pose_header_ns"]
    pending = [h for h in holds if "obstruction" not in h and stamp > h["stamp"] and pose_stamp > h["pose_stamp"]]
    if not pending:
        return []
    grid = Grid(snap["grid"])
    safe, _ = clearance_mask(grid, floor["radius_m"])
    reopened = []
    for slot in pending:
        if max(stamp-slot["stamp"], pose_stamp-slot["pose_stamp"]) > 1_400_000_000:
            slot["clear"] = 0
            slot.pop("candidate", None)
        slot.update(stamp=stamp, pose_stamp=pose_stamp)
        if floor.get("confirm_occupied_exits"):
            _observe_obstruction(floor, slot, snap, grid)
            # A rounded planner sample can miss a measured cell near the rim
            # of the swept disk. It must not also count as a clear observation.
            if "candidate" in slot or "obstruction" in slot:
                slot["clear"] = 0
                continue
        start, goal = slot["start"], slot["goal"]
        steps = max(1, math.ceil(math.dist(start, goal) * 4 / grid.resolution))
        for k in range(steps+1):
            i = grid.index([a+(b-a)*k/steps for a,b in zip(start, goal)])
            if i < 0 or not safe[i]:
                slot["clear"] = 0
                break
        else:
            slot["clear"] += 1
            if slot["clear"] >= 3:
                reopened.append(slot["exit"])
    if reopened:
        floor["exit_holds"] = [s for s in holds if s["clear"] < 3]
    return reopened


def public_frontiers(raw, floor, pose):
    """Prove exhaustion on measured cells; keep route masks out of the recorded map."""
    grid = Grid(raw)
    limits = floor["policy"]["bounds"]
    home = grid.index(floor["track"][0][1:])
    current = grid.index(pose)
    barriers, masked = set(), set()
    for receipt in floor.get("room_boundaries", []):
        a,b = [grid.local(p) for p in receipt["room_boundary_xy"]]
        for y in range(max(0,math.floor(min(a[1],b[1]))-1),min(grid.height,math.ceil(max(a[1],b[1]))+1)):
            for x in range(max(0,math.floor(min(a[0],b[0]))-1),min(grid.width,math.ceil(max(a[0],b[0]))+1)):
                i = y*grid.width+x
                p = (x+.5,y+.5)
                for dx,dy in ((1,0),(0,1)):
                    if x+dx < grid.width and y+dy < grid.height and _crossed(a,b,p,(p[0]+dx,p[1]+dy)):
                        j = i+dx+dy*grid.width
                        barriers.add((i,j))
                        masked.update((i,j))
    frontier = set()
    boundary = False
    reached = set()
    if home >= 0 and grid.cells[home] == 0:
        reached.add(home)
    queue = deque(reached)
    def inside(i):
        x,y = grid.center(i)
        return limits[0] <= x <= limits[2] and limits[1] <= y <= limits[3]
    while queue:
        i = queue.popleft()
        if i%grid.width in (0,grid.width-1) or i//grid.width in (0,grid.height-1):
            boundary = True
        for j in grid.neighbors(i):
            if j in reached or grid.cells[j] == 100 or (min(i,j),max(i,j)) in barriers:
                continue
            if not inside(j):
                boundary = True
            elif grid.cells[j] != 0:
                frontier.add(j)
            else:
                reached.add(j)
                queue.append(j)
    proof = dict(reachable_cells=len(reached),open_frontier_cells=len(frontier), resource_boundary_reached=boundary,
                 current_connected=current in reached, room_boundary_count=len(floor.get("room_boundaries",[])))
    proof["exhausted"] = current in reached and not frontier and not boundary
    planning = raw
    if masked:
        cells = list(grid.cells)
        for i in masked:
            cells[i] = 100
        clean_raw = {k: v for k, v in raw.items() if k not in ("cells_bin", "cells_b64", "shm_grid")}
        planning = {**clean_raw, "cells": cells}
    return proof, planning
