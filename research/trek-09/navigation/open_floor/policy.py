"""Single-step decisions from local observations. No access to world truth or an actuator."""
from collections import deque
from math import isfinite

from edge_contracts.occupancy import Grid, clearance_mask
from edge_contracts.open_floor import parse_order, parse_edit
from edge_contracts.patrol_work_order import verify_charge_completion
from edge_contracts.trace_content import encoded
from . import VERSION

RES = .4
MAX_STEPS = 2048
MAX_REOBSERVATIONS = 3


def require(ok, code):
    if not ok:
        raise ValueError(code)


def number(x):
    return type(x) is int and 0 <= x < 2**31


def text(x):
    return type(x) is str and x.strip() == x and 0 < len(x) <= 100 and x.isprintable()


def start(task, trace, binding, instruction):
    return dict(task_id=task, trace_id=trace, binding=binding, version=VERSION,
                order=parse_order(instruction), status="ACTIVE", revision=0, frame=0,
                excluded=[], priority=None, pending=None, doors={}, visits={}, seen=[], witnessed=[],
                charges=0, charging=False, reason=None)


def remaining(s):
    return [d for key,d in s["doors"].items() if key not in s["visits"]
            and d["category"] == s["order"]["category"] and d["zone"] not in s["excluded"]]


def summary(s):
    pending = s["pending"]
    return dict(task_id=s["task_id"], trace_id=s["trace_id"], revision=s["revision"],
                status=s["status"], frame=s["frame"], reason=s["reason"],
                operation_id=pending["operation_id"] if pending else None,
                position=s.get("pose"), energy=s.get("energy"), charges=s["charges"],
                excluded=s["excluded"], priority=s["priority"],
                checked=len(s["visits"]), known_remaining=sorted(d["entity_id"] for d in remaining(s)),
                report=s.get("report"))


def dialogue(s, revision, message):
    require(number(revision), "invalid_revision")
    edit = parse_edit(message, category=s["order"]["category"])
    kind = edit["kind"]
    if kind == "status":
        return "status"
    if revision != s["revision"]:
        return "stale_revision"
    if s["status"] != "ACTIVE":
        return "closed"
    zone = edit["zone"]
    if kind == "exclude":
        pending = s["pending"]
        if (pending and pending["kind"] == "inspect"
                and s["doors"][pending["entity_id"]]["zone"] == zone):
            return "inspection_in_flight"
        if zone in s["excluded"]:
            return "unchanged"
        s["excluded"].append(zone)
        if s["priority"] == zone:
            s["priority"] = None
    elif kind == "include":
        if zone not in s["excluded"]:
            return "unchanged"
        s["excluded"].remove(zone)
    elif kind == "prioritize":
        if zone in s["excluded"]:
            return "excluded"
        if zone == s["priority"]:
            return "unchanged"
        s["priority"] = zone
    else:
        raise ValueError("unsupported_edit")
    s["revision"] += 1
    return "revised"


def _point(p, w, h):
    require(type(p) is list and len(p) == 2 and all(number(t) for t in p)
            and p[0] < w and p[1] < h, "bad_point")
    return p[1]*w+p[0]


def observe(s, observation):
    frame = observation
    fields = {"map_id","frame","width","height","pose","dock","energy","capacity","reserve","cells","doors"}
    require(type(frame) is dict and set(frame) in (fields, fields | {"perception"}), "unexpected_observation")
    w, h = frame["width"], frame["height"]
    require(number(w) and number(h) and w >= 3 and h >= 3 and w*h <= 4096
            and text(frame["map_id"]) and number(frame["frame"]) and s["frame"] == frame["frame"],
            "stale_observation")
    pos = _point(frame["pose"], w, h)
    _point(frame["dock"], w, h)
    require(all(number(frame[k]) for k in ("capacity","reserve","energy"))
            and 0 < frame["reserve"] <= frame["energy"] <= frame["capacity"], "bad_energy")
    facts = {k:frame[k] for k in fields - {"cells", "doors", "frame"}}
    if "map_id" in s:
        require(all(s[k] == value for k,value in facts.items()), "site_or_pose_changed")
        require(("perception" in frame) == ("sample_sequence" in s), "perception_mode_changed")
    temporary = set()
    complete = True
    if "perception" in frame:
        quality = frame["perception"]
        require(type(quality) is dict and set(quality) == {"sequence","doors_complete","obstructions"}
                and type(quality["doors_complete"]) is bool and type(quality["obstructions"]) is list
                and len(quality["obstructions"]) <= w*h, "invalid_perception")
        require(number(quality["sequence"]) and quality["sequence"] > s.get("sample_sequence", -1),
                "stale_perception")
        complete = quality["doors_complete"]
        temporary = {_point(p, w, h) for p in quality["obstructions"]}
        require(len(temporary) == len(quality["obstructions"]), "invalid_obstruction")
    visible = {}
    require(type(frame["cells"]) is list and type(frame["doors"]) is list, "bad_observations")
    for row in frame["cells"]:
        require(type(row) is list and len(row) == 3 and number(row[2]) and row[2] in (0,100), "bad_cell")
        i = _point(row[:2], w, h)
        require(i not in visible and (i in temporary or "cells" not in s or s["cells"][i] in (-1,row[2])),
                "conflicting_static_cell")
        visible[i] = row[2]
    require(visible.get(pos) == 0, "unobserved_pose")
    require(all(visible.get(i) == 100 for i in temporary), "invalid_obstruction")
    readings = {}
    for door in frame["doors"]:
        require(type(door) is dict and set(door) == {"entity_id","label","category","zone","point"}
                and all(text(v) for k,v in door.items() if k != "point"), "bad_door")
        key = door["entity_id"]
        i = _point(door["point"], w, h)
        require(visible.get(i) == 0 and key not in readings
                and s["doors"].get(key,door) == door, "conflicting_door")
        readings[key] = door
    require(len(s["doors"].keys() | readings.keys()) <= 256 and (not complete or all(
            key in readings for key,d in s["doors"].items()
            if visible.get(_point(d["point"],w,h)) == 0)), "door_evidence_missing")
    # Only the request identity and resampling debt survive a degraded reading.
    # Do not turn a temporary return into a static wall or silently reuse an old clear cell.
    if "map_id" not in s:
        s.update(facts, start=frame["pose"], cells=[-1]*(w*h))
    if "perception" in frame:
        s["sample_sequence"] = quality["sequence"]
        missing = set(s.get("resample_cells", ()))
        blocked = set(s.get("resample_blocked", ()))
        if not complete or temporary or not missing <= visible.keys() or any(visible.get(i) != 0 for i in blocked):
            retries = s.get("resamples", 0) + 1
            s.update(resample_cells=sorted(missing | visible.keys()), resample_blocked=sorted(blocked | temporary),
                     resamples=retries, reason="awaiting_observation")
            if retries > MAX_REOBSERVATIONS:
                s.update(status="BLOCKED", reason="observation_budget")
            return False
        s.update(resamples=0, resample_cells=[], resample_blocked=[], reason=None)
    for i, value in visible.items():
        s["cells"][i] = value
    if pos not in s["seen"]:
        s["seen"].append(pos)
    s["doors"].update(readings)
    return True


def _tree(grid, safe, origin):
    parents, distance = {origin: None}, {origin: 0}
    queue = deque([origin])
    while queue:
        p = queue.popleft()
        for q in grid.neighbors(p):
            if safe[q] and q not in parents:
                parents[q], distance[q] = p, distance[p]+1
                queue.append(q)
    return parents, distance


def _next(parents, goal, here):
    while parents[goal] != here:
        goal = parents[goal]
    return goal


def _boundary(grid, distances):
    # A neighbouring body centre could enlarge the safe component if the
    # missing footprint cells were free. Do not turn "no waypoint" into success.
    w, h = grid.width, grid.height
    for p in distances:
        for q in grid.neighbors(p):
            x,y = q%w,q//w
            if q in distances or not (0 < x < w-1 and 0 < y < h-1):
                continue
            square = [grid.cells[q+w*b+a] for a in (-1,0,1) for b in (-1,0,1)]
            if 100 not in square and -1 in square:
                yield p


def _explore(s, grid, raw, distances, frontier):
    w,h = grid.width,grid.height
    result = frontier(dict(grid=raw, pose=[(v+.5)*RES for v in s["pose"]], bounds=[0,0,w*RES,h*RES],
                           footprint_radius=.28, max_step=RES,
                           visited=[grid.center(i) for i in s["seen"]]))
    require(type(result) is dict and result.get("state") in ("WAYPOINT", "COMPLETE", "PARTIAL", "BLOCKED"),
            "invalid_frontier")
    if result["state"] == "WAYPOINT":
        q = grid.index(result["goal"])
        require(distances.get(q) == 1, "unsafe_frontier")
        return q
    require(result["state"] == "COMPLETE" or (result["state"] == "PARTIAL"
            and result.get("reason") == "no_new_reachable_frontier"),
            "frontier_unavailable")
    boundary = set(_boundary(grid, distances))
    unseen = boundary.difference(s["seen"])
    if unseen:
        return min(unseen, key=lambda i:(distances[i],i))
    require(not boundary, "incomplete_local_view")
    return None


def _decision(s, frontier):
    w,h = s["width"],s["height"]
    raw = dict(width=w,height=h,cells=s["cells"],resolution=RES,origin=[0,0,0],frame="odom")
    grid = Grid(raw)
    safe, _ = clearance_mask(grid,.28)
    here = _point(s["pose"],w,h)
    dock = _point(s["dock"],w,h)
    require(safe[here] and safe[dock], "unverified_footprint")
    parents, distances = _tree(grid, safe, here)
    require(dock in distances and distances[dock]+s["reserve"] <= s["energy"], "no_safe_return")
    if s["charging"]:
        if here == dock:
            return "charge", here, None
        return "move", _next(parents,dock,here), None
    todo = remaining(s)
    choices = []
    for d in todo:
        point = _point(d["point"],w,h)
        if point in distances:
            choices.append((d["zone"] != s["priority"], distances[point], d["entity_id"], point))
    if choices:
        _,_,key,goal = min(choices)
        if goal == here:
            return "inspect", here, key
    else:
        goal = _explore(s,grid,raw,distances,frontier)
        if goal is None:
            require(not todo, "unreachable_door")
            goal = _point(s["start"],w,h)
            require(goal in distances, "cannot_return_to_start")
            if goal == here:
                return "report", here, None
    step = _next(parents,goal,here)
    _, back = _tree(grid,safe,dock)
    if s["energy"]-1 < back[step]+s["reserve"]:
        require(s["energy"] < s["capacity"] and 2*back[step]+s["reserve"] <= s["capacity"],
                "insufficient_round_trip_capacity")
        s["charging"] = True
        if here == dock:
            return "charge", here, None
        step = _next(parents,dock,here)
    return "move", step, None


def report(s):
    visits = sorted(s["visits"].values(), key=lambda v: v["frame"])
    excluded = [d for key,d in s["doors"].items() if key not in s["visits"]
                and d["category"] == s["order"]["category"] and d["zone"] in s["excluded"]]
    return dict(task_id=s["task_id"], trace_id=s["trace_id"], map_id=s["map_id"],
                start=s["start"], returned=s["pose"], revision=s["revision"],
                scope="reachable_observed", checks=visits,
                review=sorted(v["entity_id"] for v in visits if v["outcome"] != "clear"),
                excluded=sorted(d["entity_id"] for d in excluded), charges=s["charges"])


def issue(s, observation, frontier):
    require(s["status"] == "ACTIVE" and not s["pending"], "not_dispatchable")
    if not observe(s, observation):
        return
    try:
        kind, goal, entity = _decision(s, frontier)
    except ValueError as exc:
        s.update(status="BLOCKED", reason=str(exc))
        return
    if kind == "report":
        s.update(status="RETURNED", report=report(s))
        return
    require(s["frame"] < MAX_STEPS, "step_budget")
    cmd = dict(task_id=s["task_id"], trace_id=s["trace_id"], revision=s["revision"],
               operation_id=f"{s['task_id']}/floor/{s['frame']+1}", map_id=s["map_id"],
               kind=kind, frame=s["frame"], point=[goal%s["width"],goal//s["width"]])
    if entity:
        cmd["entity_id"] = entity
    s["pending"] = cmd


def acknowledge(s, receipt):
    cmd = s["pending"]
    require(cmd is not None and s["status"] == "ACTIVE", "no_pending_operation")
    extra = {"move":set(), "inspect":{"entity_id","outcome"}, "charge":{"samples"}}[cmd["kind"]]
    require(type(receipt) is dict and set(receipt) == {"command","frame","pose","energy","stopped","event_id"} | extra
            and encoded(receipt["command"]) == encoded(cmd) and number(receipt["frame"])
            and receipt["frame"] == s["frame"] + 1 and receipt["stopped"] is True
            and text(receipt["event_id"]) and encoded(receipt["pose"]) == encoded(cmd["point"]),
            "invalid_operation_witness")
    require(receipt["event_id"] not in s["witnessed"], "reused_receipt")
    kind = cmd["kind"]
    energy = s["capacity"] if kind == "charge" else s["energy"] - int(kind == "move")
    require(number(receipt["energy"]) and receipt["energy"] == energy, "energy_mismatch")
    if kind == "inspect":
        key = cmd["entity_id"]
        require(receipt["entity_id"] == key and s["doors"][key]["point"] == s["pose"]
                and receipt["outcome"] in ("clear","occupied","unknown","closed"), "invalid_observation")
        s["visits"][key] = dict(s["doors"][key], outcome=receipt["outcome"], frame=receipt["frame"],
                                 operation_id=cmd["operation_id"], event_id=receipt["event_id"])
    if kind == "charge":
        samples = receipt["samples"]
        require(s["pose"] == s["dock"] and type(samples) is list and 3 <= len(samples) <= 64
                and all(type(row) is dict and row.get("operation_id") == cmd["operation_id"]
                        and row.get("contact_engaged") is True
                        and all(type(row.get(k)) in (float,int) and isfinite(row[k])
                                for k in ("current_a","soc_pct")) for row in samples),
                "unbound_charge")
        levels = [100*s["energy"]/s["capacity"]] + [row["soc_pct"] for row in samples]
        require(all(a <= b <= 100 for a,b in zip(levels,levels[1:]))
                and levels[0] < levels[-1], "charge_not_advanced")
        verdict = verify_charge_completion(samples,min_charge_current_a=1.,min_samples=3,
                                           target_resume_soc_pct=100.)
        require(verdict["confirmed"] is True, "insufficient_charge")
        s.update(charges=s["charges"]+1, charging=False)
    s["witnessed"].append(receipt["event_id"])
    s.update(pose=receipt["pose"], frame=receipt["frame"], energy=energy, pending=None)
