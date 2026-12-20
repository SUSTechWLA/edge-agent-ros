"""SDD-140 AC-2. Rank reachable views using only the current odometry map and trail.

A gap between measured wall ends is a reason to look, never evidence of free
space. Only the grid's ROAM provider can propose a path to a chosen view.
"""
import math

from edge_contracts.occupancy import finite
from exploration.survey_grid import HORIZON, RADIUS, RES, check, prefix

VERSION = "1.2.1"
PAD = math.ceil(RADIUS/RES)


def _reachable(grid, safe, start, *, local=True):
    """Flood for ranking only. Distances are conservative four-connected costs."""
    origin = grid.index(start)
    check(origin >= 0 and safe[origin], "pose_without_clearance")
    steps = {origin: 0}
    queue = [origin]
    w = grid.width
    boundary = []
    for i in queue:
        if local and steps[i]*RES > 2*HORIZON:
            break
        edge = False
        for j in (i-1, i+1, i-w, i+w):
            # The footprint mask has a blocked border on all sides.
            if not safe[j]:
                edge = True
            elif j not in steps:
                steps[j] = steps[i]+1
                queue.append(j)
        if edge:
            boundary.append(i)
    return steps, boundary


def _approach(grid, start, steps, goal):
    """Keep remote views as priorities, but ask ROAM for just a local approach.

    The flood gradient supplies a subgoal even on the return out of a dead
    end. The flood itself never contributes a chord to the dispatched path.
    """
    w = grid.width
    x, y = grid.center(goal)
    u, v = x-start[0], y-start[1]

    def deviation(j):
        a, b = grid.center(j)
        return abs((a-x)*v-(b-y)*u)

    i = goal
    while steps[i]*RES > HORIZON:
        i = min((j for j in (i-1,i+1,i-w,i+w) if steps.get(j) == steps[i]-1),
                key=deviation)
    return grid.center(i)


def _gaps(grid, start):
    """Opposing line ends in the same observation neighbourhood, any orientation."""
    w = grid.width
    center = grid.index(start)
    window = math.ceil(1.5*HORIZON/RES)
    cx, cy = center % w, center // w
    walls = {(i % w, i // w)
             for y in range(max(0, cy-window), min(grid.height, cy+window+1))
             for i in range(y*w+max(0, cx-window), y*w+min(w, cx+window+1))
             if grid.cells[i] > 0}
    ends = []
    for x, y in sorted(walls):
        # At an end most of the nearby support lies on one side.
        dx = dy = n = 0
        for a in range(x-4, x+5):
            for b in range(y-4, y+5):
                if (a,b) in walls:
                    dx += x-a
                    dy += y-b
                    n += 1
        norm = math.hypot(dx, dy)
        if n >= 4 and norm >= 1.3*n:
            ends.append((x, y, dx/norm, dy/norm))
    for idx, (x, y, u, v) in enumerate(ends):
        for a, b, s, t in ends[idx+1:]:
            dx, dy = a-x, b-y
            width = math.hypot(dx, dy)
            if not 2*PAD+2 <= width <= 6*RADIUS/RES:
                continue
            dx, dy = dx/width, dy/width
            if dx*u+dy*v < .78 or dx*s+dy*t > -.78:
                continue
            if any((round(x+k*dx),round(y+k*dy)) in walls for k in range(2,int(width)-1)):
                continue
            left, right = grid.center(y*w+x), grid.center(b*w+a)
            middle = [(p+q)/2 for p,q in zip(left,right)]
            if grid.cells[grid.index(middle)] == 0:
                yield middle, (-dy, dx), width*RES


def _opening_views(grid, start, stops, steps):
    def unexplored(point):
        # A distant gap on the far side of the just traversed passage may
        # merely point back into the known room. Withhold the priority bonus
        # if most of the approach doubles back. Frontier search remains
        # available for a necessary return out of a dead end.
        minimum = max(1.2, .4*math.dist(point,start))
        return math.dist(point,start) >= minimum and all(math.dist(point,p) >= minimum for p in stops)

    for (x,y), (u,v), width in _gaps(grid, start):
        # A shallow recess also has two wall ends. An approach on the near
        # side is not evidence that the threshold itself can be reached.
        center = grid.index((x,y))
        if center not in steps:
            continue
        # Look through the opening away from the measured approach. Ignore
        # already traversed openings even if the final stop changed yaw.
        sides = [(a-x)*u+(b-y)*v for a,b in [start,*reversed(stops)]
                 if abs((a-x)*v-(b-y)*u) <= width/2+.6 and math.hypot(a-x,b-y) <= 4.]
        if (sides and min(sides) < -RADIUS and max(sides) > RADIUS
                and max(map(abs, sides)) > 2*RADIUS):
            continue
        side = next((d for d in reversed(sides) if abs(d) > RADIUS), (start[0]-x)*u+(start[1]-y)*v)
        if side > 0:
            u, v = -u, -v
        for k in range(4, 0, -1):
            point = [x+k*RADIUS*u, y+k*RADIUS*v]
            i = grid.index(point)
            if i not in steps or steps[i]*RES > 2*HORIZON:
                continue
            if not unexplored(point):
                break
            yield 40 + k - steps[i]*RES, i, "opening", [x,y]
            break
        else:
            # A reachable threshold with several unknown directions can be
            # inspected. Prefer confirmed through views over these approaches.
            if (_visibility(grid,center) >= 2 and steps[center]*RES <= 2*HORIZON
                    and unexplored((x,y))):
                yield 24 - .7*steps[center]*RES, center, "threshold", [x,y]


def _visibility(grid, i):
    """Count unknown directions. Reject a lone gap between wall returns."""
    w = grid.width
    count = 0
    for stride in (1,-1,w,-w,w-1,w+1,1-w,-1-w):
        for k in range(PAD+1,2*PAD+2):
            j = i+k*stride
            cell = grid.cells[j]
            if cell:
                if cell < 0 and not any(grid.cells[p] > 0 for p in (j-1,j+1,j-w,j+w)):
                    count += 1
                break
    return count


def _wall_support(grid, i):
    # Around a fresh viewpoint, a sustained return suggests another facade
    # worth looking along. An isolated hit does not confer a priority bonus.
    w = grid.width
    x, y = i%w, i//w
    radius = 3./RES
    hits = 0
    for row in range(max(0,y-int(radius)), min(grid.height,y+int(radius)+1)):
        half = int(math.sqrt(radius*radius-(y-row)**2))
        cells = grid.cells[row*w+max(0,x-half):row*w+min(w,x+half+1)]
        hits += cells.count(100)
        if hits >= 3*PAD:
            break
    return max(0.,min(1.,(hits-PAD)/(2*PAD)))


def _frontiers(grid, start, stops, steps, boundary, bearing):
    u, v = math.cos(bearing), math.sin(bearing)
    # In wide open space, let a fresh lateral view outrank another straight
    # extension after travelling two sensor horizons in the same direction.
    previous = next((p for p in reversed(stops) if math.dist(start,p) >= 2*HORIZON), None)
    straight = previous and ((start[0]-previous[0])*u+(start[1]-previous[1])*v
                             > .93*math.dist(start,previous))
    bins = {}
    for p in stops:
        bins.setdefault((math.floor(p[0]/6), math.floor(p[1]/6)), []).append(p)
    for i in boundary:
        visible = _visibility(grid,i)
        if not visible:
            continue
        point = grid.center(i)
        x, y = point[0]-start[0], point[1]-start[1]
        distance = math.hypot(x,y)
        a, b = math.floor(point[0]/6), math.floor(point[1]/6)
        fresh = min(distance, min((math.dist(point,p) for m in range(a-1,a+2)
                                   for n in range(b-1,b+2) for p in bins.get((m,n),())), default=6.))
        if fresh < 1.4:
            continue
        alignment = (x*u+y*v)/distance
        # Do not penalize diagonal views for the Manhattan flood's anisotropy.
        cost = max(distance, steps[i]*RES/math.sqrt(2.))
        heading = 2*alignment - (4*alignment**2 if straight else 0.)
        score = 1.5*min(fresh,6.) + heading + .35*visible - .42*cost
        if alignment > .18 and fresh >= 3. and distance <= 1.5*HORIZON:
            score += 1.8*_wall_support(grid,i)
        yield score, i, "frontier", None


def _throat(grid, safe, path):
    """Find the centre line of the first sustained narrow strip on this route."""
    w = grid.width
    previous = None
    strip = []
    for a,b in zip(path,path[1:]):
        n = max(1, math.ceil(math.dist(a,b)/RES))
        for k in range(n):
            i = grid.index([x+(y-x)*k/n for x,y in zip(a,b)])
            if i == previous:
                continue
            previous = i
            # Use the shorter admission span through the cell. The midpoint
            # can be between cells, including at a two-cell-wide constriction.
            widths = []
            for stride in (1,w):
                lo = next((d for d in (1,2,3) if not safe[i-d*stride]),4)
                hi = next((d for d in (1,2,3) if not safe[i+d*stride]),4)
                if lo+hi <= 4:
                    widths.append((lo+hi,stride,lo,hi))
            if not widths:
                strip.clear()
                continue
            _,stride,lo,hi = min(widths)
            left, right = grid.center(i-(lo-1)*stride), grid.center(i+(hi-1)*stride)
            strip.append([(x+y)/2 for x,y in zip(left,right)])
            first, last = strip[0], strip[-1]
            length = math.dist(first,last)
            if length >= RADIUS:
                # One wall return entering/leaving a cell should not swing
                # the approach angle. Use the median of nearly axial strips.
                for axis in (0,1):
                    values = sorted(p[axis] for p in strip)
                    if values[-1]-values[0] <= RES+1e-9:
                        entry = first.copy()
                        entry[axis] = values[len(values)//2]
                        direction = [0.,0.]
                        direction[1-axis] = math.copysign(1.,last[1-axis]-first[1-axis])
                        return entry, direction
                return first, [(x-y)/length for x,y in zip(last,first)]
    return None


def stage_entry(survey, pose, plan):
    """Offer a separate pre-entry stop to consumers able to resume after arrival.

    approach_to is a suggestion for the next operation. It does not authorize
    continuation, change the original destination receipt, or mutate the map.
    """
    path = plan["path"]
    check(survey.live and pose["epoch"] == survey.epoch and pose["scan_ns"] == survey.scan_ns
          and plan["revision"] == survey.revision and plan["scan_ns"] == survey.scan_ns,
          "current scan required")
    check(survey.admitted(path), "route outside observed clearance")
    throat = _throat(*survey.clearance(), path)
    if not throat:
        return plan
    (x,y), (u,v) = throat
    dx, dy = x-pose["x"], y-pose["y"]
    ahead, lateral = dx*u+dy*v, abs(dx*v-dy*u)
    if ahead < 2*RES or lateral < .75*RES:
        return plan
    # Approach along the measured centre line. Keep the stop out of the
    # constriction, leaving room to pivot and re-observe the opposite jamb.
    setback = min(RADIUS, ahead if lateral >= 2*RES else max(RES, ahead-1.5*RES))
    point = [x-setback*u, y-setback*v]
    if math.dist(point,path[0]) < .23 or not survey.admitted([path[0],point,[x,y]]):
        return plan
    approach = survey.route(pose, point, local=True)
    if approach["length"] >= plan["length"]-.2:
        return plan
    return dict(plan | approach, source=plan["source"], sector="align",
                approach_to=plan["goal"], entrance=[x,y])


def center_passage(survey, pose, plan, *, meters=None):
    """Prefer the measured centre of an axial bottleneck over the midpoint of grid rows.

    Scan returns only rank an alternative. A failed fit or a blocked anchor
    keeps the original admitted plan. Explicit navigation keeps its endpoint.
    """
    hits = survey.current_scan(pose)
    check(plan["revision"] == survey.revision and plan["scan_ns"] == survey.scan_ns,
          "current scan required")
    path = plan["path"]
    check(survey.admitted(path), "route outside observed clearance")
    if not hits or plan["length"] > 16:
        return plan
    grid, safe = survey.clearance()
    throat = _throat(grid,safe,path)
    if not throat:
        return plan
    (x,y),(u,v) = throat
    if u*v:
        return plan
    stride = grid.width if u else 1
    end = 0.
    for n in range(1,math.ceil(HORIZON/RES)):
        distance = n*RES
        i = grid.index((x+u*distance,y+v*distance))
        if i < 0 or not safe[i] or safe[i-3*stride] or safe[i+3*stride]:
            break
        end = distance
    if end < RADIUS-1e-6:
        return plan
    left, right = [], []
    for a,b in hits:
        along = (a-x)*u+(b-y)*v
        side = (b-y)*u-(a-x)*v
        if 0 <= along <= end and RADIUS-RES <= abs(side) <= RADIUS+3*RES:
            (left if side>0 else right).append(abs(side))
    if min(len(left),len(right)) < 4:
        return plan
    # Use the inner quartile to resist the outer faces at each jamb.
    l = sorted(left)[len(left)//4]
    r = sorted(right)[len(right)//4]
    offset = (l-r)/2
    if not .15*RES <= abs(offset) <= RES or l+r < 2*RADIUS:
        return plan
    cx,cy = grid.center(grid.index((x-v*offset,y+u*offset)))
    if math.dist((x,y),(cx,cy)) < .25*RES:
        return plan
    ahead = (cx-pose["x"])*u+(cy-pose["y"])*v
    beyond = (plan["goal"][0]-cx)*u+(plan["goal"][1]-cy)*v - end
    if ahead < -RES or beyond < 0.:
        return plan
    # Delay the outgoing bend until the reference point has left the strip.
    release = end + min(2*RES,beyond/2)
    via = [[cx+u*d,cy+v*d] for d in (max(0.,2*RES-ahead),release)]
    if math.dist(via[-1],plan["goal"]) < .25 or not survey.admitted(via):
        return plan
    try:
        route = survey.route(pose, plan["goal"], local=True, via=via)
    except ValueError:
        return plan
    if route["length"] > plan["length"]+RADIUS:
        return plan
    if meters is not None:
        path = prefix(route["path"], meters)
        check(survey.admitted(path), "route outside observed clearance")
        route.update(path=path, goal=path[-1], length=math.fsum(map(math.dist,path,path[1:])))
    evidence = dict(scan_ns=survey.scan_ns, left_hits=len(left), right_hits=len(right),
                    offset_m=round(offset,4), width_m=round(l+r,4), via=via)
    return dict(plan | route, source=plan["source"], passage=evidence)


def view_progress(previous, area, point, epoch):
    """Keep bounded, same-frame evidence only after a verified observation stop."""
    if not previous or previous.get("epoch") != epoch or area < previous.get("known_m2",0):
        return dict(epoch=epoch, known_m2=area, gain_m2=None, stagnant=[])
    delta = round(area-previous["known_m2"],3)
    tail = (previous["stagnant"]+[list(point)])[-8:] if delta<1. else []
    return dict(epoch=epoch, known_m2=area, gain_m2=delta, stagnant=tail)


def novel_view(grid, candidate, stagnant):
    _, i, sector, _ = candidate
    return (sector != "frontier" or
            all(math.dist(grid.center(i),p)>=3. for p in stagnant))


def departure_rank(grid, start, bearing, option):
    """Prefer a supported, unvisited view over pivoting to a near recess at launch.

    A ranking only. The candidate must still pass every normal ROAM and live check.
    No bearing is preferred if the only opening is behind the vehicle.
    """
    score, i, kind, opening = option
    if kind != "opening" or opening is None:
        return option, None
    x, y = grid.center(i)
    dx, dy = x-start[0], y-start[1]
    along = dx*math.cos(bearing) + dy*math.sin(bearing)
    alignment = along / max(RES, math.hypot(dx, dy))
    reach = math.dist(opening, (x,y))
    # Saturate all bonuses and keep narrow but reachable openings as options.
    gain = min(1., reach/(2*RADIUS)) * min(1., math.dist(start, opening)/(2*RADIUS))
    weight = 3.*alignment + 2.*gain
    return (score+weight, i, kind, opening), dict(heading_cos=round(alignment,4),
        depth_m=round(reach,4), rank_delta=round(weight,4), prior=round(score,4))


def explore(survey, pose, meters=5, *, through=None, progress=None, orient_first=False):
    """Propose at most one bounded continuous leg, without dispatch or history writes."""
    check(finite(meters) and .2 <= meters <= 20, "invalid travel budget")
    check(survey.live and pose["epoch"] == survey.epoch and pose["scan_ns"] == survey.scan_ns,
          "current scan required")
    if through is not None:
        result = survey.route(pose, through, local=True)
        path = prefix(result["path"], meters)
        length = math.fsum(map(math.dist,path,path[1:]))
        check(length >= .19 and survey.admitted(path), "short or obstructed approach")
        plan = dict(result, path=path, goal=path[-1], length=length, source="roam_coverage",
                    sector="through", frontier=through)
        return center_passage(survey, pose, plan, meters=meters)
    start = [pose["x"], pose["y"]]
    grid, safe = survey.clearance()
    steps, boundary = _reachable(grid, safe, start)
    bearing = pose["yaw"]
    for p in reversed(survey.stops):
        if math.dist(start,p) >= 2.5:
            bearing = math.atan2(start[1]-p[1], start[0]-p[0])
            break
    choices = list(_opening_views(grid, start, survey.stops, steps))
    ranking = {}
    if orient_first and len(survey.stops)==1 and len(choices)>1:
        ranked = [departure_rank(grid, start, bearing, c) for c in choices]
        ranking = {c[1]: evidence for c,evidence in ranked if evidence}
        choices = [c for c,_ in ranked]
    stagnant = progress.get("stagnant",[]) if progress and progress.get("epoch")==survey.epoch else []
    if len(stagnant) >= 2:
        # The local frontier may be an occluded wall, with no new free space.
        # Allow transit through the old corridor to reach a more distant view.
        steps, boundary = _reachable(grid, safe, start, local=False)
        choices.extend(c for c in _frontiers(grid, start, survey.stops, steps, boundary, bearing)
                       if novel_view(grid,c,stagnant))
    else:
        choices.extend(_frontiers(grid, start, survey.stops, steps, boundary, bearing))
        if not choices:
            steps, boundary = _reachable(grid, safe, start, local=False)
            choices.extend(_frontiers(grid, start, survey.stops, steps, boundary, bearing))
    reason = "no new reachable view"
    attempted = []
    for score, i, sector, opening in sorted(choices, reverse=True):
        point = grid.center(i)
        if any(math.dist(point, other) < RADIUS for other in attempted):
            continue
        attempted.append(point)
        try:
            result = survey.route(pose, _approach(grid, start, steps, i), local=True)
        except ValueError as exc:
            reason = str(exc)
            if len(attempted) >= 3:
                break
            continue
        path = prefix(result["path"], meters)
        # An observation stop can stay short of the last free cell. Avoid
        # parking precisely on a volatile frontier at the edge of visibility.
        if sector=="frontier":
            while len(path)>3 and math.dist(path[0],path[-2])>2.:
                last = grid.index(path[-1])
                if all(safe[last+d] for d in (-1,1,grid.width,-grid.width)):
                    break
                path.pop()
        length = math.fsum(map(math.dist, path, path[1:]))
        check(length >= .19 and survey.admitted(path), "short or obstructed approach")
        radius = 2*PAD+3
        gain = sum(grid.cells[i+j*grid.width-radius:i+j*grid.width+radius+1].count(-1)
                   for j in range(-radius,radius+1))
        plan = dict(result, path=path, length=length, goal=path[-1], source="roam_coverage",
                    sector=sector, frontier=point, opening=opening, bearing=bearing,
                    potential_unknown_cells=gain, score=round(score,3))
        if sector=="opening" and i in ranking:
            plan["departure"] = ranking[i]
        staged = stage_entry(survey, pose, plan)
        if staged["sector"] == "align":
            return staged
        return center_passage(survey, pose, staged, meters=meters)
    raise ValueError(reason)
