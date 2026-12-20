"""Plan one bounded straight leg using an observed ROS occupancy grid, in metres."""
from collections import deque
import math

from edge_contracts.occupancy import Grid, clearance_mask, finite


def _open_directions(grid, inside, unknown, index, look):
    """Count cardinal rays whose first non-free cell is unknown within the ROI.

    A wall hides the unknowns behind it. The probes rank already admissible
    vantages only. They never turn a ray or an unseen cell into a free path.
    """
    w = grid.width
    y, x = divmod(index, w)
    count = 0
    for delta, available in ((-1, x), (1, w-1-x), (-w, y), (w, grid.height-1-y)):
        j = index
        for _ in range(min(look, available)):
            j += delta
            if not inside[j] or grid.cells[j] != 0:
                count += bool(inside[j] and unknown[j])
                break
    return count


def _masks(grid, bounds, radius, *, precomputed=None):
    """Also exclude cells whose footprint crosses the exploration region."""
    w, h = grid.width, grid.height
    inside = bytearray(w*h)
    safe, pad = (bytearray(precomputed[0]), precomputed[1]) if precomputed is not None else clearance_mask(grid, radius)
    unknown = bytearray(w*h)
    x0, y0, x1, y1 = bounds
    for y in range(h):
        for x in range(w):
            i = y*w+x
            wx, wy = grid.center(i)
            inside[i] = x0 <= wx <= x1 and y0 <= wy <= y1
            unknown[i] = inside[i] and grid.cells[i] < 0
            safe[i] = safe[i] and x0+radius <= wx <= x1-radius and y0+radius <= wy <= y1-radius
    return inside, unknown, safe, pad


def plan_frontier(grid, pose_xy, *, bounds, footprint_radius=0.28, min_step=0, max_step=0.65, visited=(),
                  observed_window=False):
    """Return WAYPOINT, COMPLETE, PARTIAL or BLOCKED. Only zero-valued cells can be traversed.

    bounds is [xmin,ymin,xmax,ymax] in the grid frame. visited is a sequence of
    already reached waypoint coordinates for this attempt. The next leg is one
    straight subset of a reachable path. Set min_step above the controller's
    arrival tolerance. Re-observe after executing that leg.
    """
    result = {"state": "BLOCKED", "goal": None, "path": [], "known_cells": 0, "total_cells": 0}
    try:
        g = Grid(grid)
        x0, y0, x1, y1 = bounds
        px, py = pose_xy
        if not all(finite(v) for v in (*bounds,px,py,footprint_radius,min_step,max_step)):
            raise ValueError("invalid_limits_or_pose")
        if x0 >= x1 or y0 >= y1 or footprint_radius < 0 or max_step <= 0 or not 0 <= min_step <= max_step:
            raise ValueError("invalid_limits_or_pose")
        if footprint_radius > min(x1-x0,y1-y0,g.width*g.resolution,g.height*g.resolution)/2:
            raise ValueError("pose_without_clearance")
        if len(visited) > 4096 or any(len(p) != 2 or not all(finite(v) for v in p) for p in visited):
            raise ValueError("invalid_visited")
        for point in ((x0,y0),(x1,y0),(x0,y1),(x1,y1)):
            u,v = g.local(point)
            if not observed_window and not (-1e-7 <= u <= g.width+1e-7 and -1e-7 <= v <= g.height+1e-7):
                raise ValueError("bounds_outside_grid")
    except (KeyError,TypeError,ValueError,OverflowError) as exc:
        return {**result, "reason": str(exc)}

    from edge_contracts.fast_grid_native import native_frontier_candidates
    raw_safe, pad = clearance_mask(g, footprint_radius)
    native_res = native_frontier_candidates(
        cells=g.cells,
        safe_mask=raw_safe,
        w=g.width,
        h=g.height,
        pad=pad,
        resolution=g.resolution,
        ox=g.ox,
        oy=g.oy,
        yaw=g.yaw,
        bounds=bounds,
        radius=footprint_radius,
    )
    if native_res is not None:
        inside, unknown, safe, cand_mask, native_gains, total, unknown_count = native_res
    else:
        inside, unknown, safe, pad = _masks(g, bounds, footprint_radius, precomputed=(raw_safe, pad))
        total = sum(inside)
        unknown_count = sum(unknown)
        cand_mask = None
        native_gains = None
    result.update(known_cells=total-unknown_count, total_cells=total, frame=g.frame)
    if not (x0+footprint_radius <= px <= x1-footprint_radius and
            y0+footprint_radius <= py <= y1-footprint_radius):
        return {**result, "reason": "pose_without_clearance"}
    start = g.index(pose_xy)
    if start < 0 or not safe[start]:
        return {**result, "reason": "pose_without_clearance"}
    if unknown_count == 0:
        return {**result, "state": "COMPLETE", "reason": "roi_observed"}

    if cand_mask is None:
        # Approach the free side of the frontier through free cells. A wall must not
        # create a candidate simply because unknown cells lie close on its far side.
        ring = {i for i,v in enumerate(g.cells) if inside[i] and v == 0
                and any(unknown[j] for j in g.neighbors(i))}
        seen = set(ring)
        candidates = set()
        for _ in range(2*pad+2):
            candidates.update(i for i in ring if safe[i])
            if not ring:
                break
            ring = {j for i in ring for j in g.neighbors(i)
                    if inside[j] and g.cells[j] == 0 and j not in seen}
            seen.update(ring)
        is_candidate = candidates.__contains__
    else:
        is_candidate = lambda idx: bool(cand_mask[idx])

    # Path admission and frontier discovery are independent. Never cross an unknown gap.
    # Exclude the current stop and already observed vantages within one position tolerance.
    stops = [pose_xy, *visited]
    min_advance = max(g.resolution, min(.25, max_step/2))
    # Compare only nearby stops while searching. A long journey never requires
    # scanning the whole fine-resolution grid once for each previous stop.
    stop_bins = {}
    def bin_at(point):
        return (math.floor((point[0]-x0)/min_advance), math.floor((point[1]-y0)/min_advance))
    for stop in stops:
        if x0 <= stop[0] <= x1 and y0 <= stop[1] <= y1:
            stop_bins.setdefault(bin_at(stop),set()).add(tuple(stop))
    def already_seen(i):
        point = g.center(i)
        bx,by = bin_at(point)
        return any(math.dist(point,p)<min_advance
                   for x in range(bx-1,bx+2) for y in range(by-1,by+2)
                   for p in stop_bins.get((x,y),()))
    look = 2*pad+3
    window_area = (2*look+1)**2
    if native_gains is not None:
        def gain(i):
            return native_gains[i]
    else:
        # Estimate potential new observations, not visibility through obstacles.
        # A prefix sum keeps ranking independent of the pixel area of the lookahead window.
        stride = g.width+1
        summed = [0]*(stride*(g.height+1))
        for y in range(g.height):
            acc = 0
            for x in range(g.width):
                acc += unknown[y*g.width+x]
                summed[(y+1)*stride+x+1] = summed[y*stride+x+1]+acc
        def gain(i):
            y,x = divmod(i,g.width)
            top, bottom = max(0,y-look)*stride, min(g.height,y+look+1)*stride
            left, right = max(0,x-look), min(g.width,x+look+1)
            return summed[bottom+right]-summed[top+right]-summed[bottom+left]+summed[top+left]
    # Seed the BFS with straight rays. A ray becomes a normal search path once
    # its first leg is long enough to move the controller. Short ray prefixes
    # do not mark a cell visited: another admissible path may reach that cell.
    reached = {start}
    queue = deque([(start,0,0,start,False)])
    short_leg = clipped_leg = False
    target = None
    goal = direction = None
    best = None
    while queue:
        i, distance, heading, first_end, admitted = queue.popleft()
        if admitted and is_candidate(i) and not already_seen(i):
            new_area = gain(i)
            # SDD-160 AC-3. Give equal weight to exposed directions and the
            # fraction of unknown cells in the nominal window. The former
            # favours locally open branches, the latter retains oblique views.
            exposed = _open_directions(g, inside, unknown, i, look)
            gain_fraction = exposed/4 + new_area/window_area
            rank = (gain_fraction/(distance+look),new_area,-distance,-i)
            if best is None or rank > best:
                target, goal, direction, best = i, first_end, heading, rank
        for j in g.neighbors(i):
            if not safe[j] or j == start:
                continue
            step = j-i
            straight = heading == 0 or (i == first_end and heading == step)
            if not admitted and not straight:
                continue
            end = first_end
            if straight:
                advance = math.dist(g.center(j),pose_xy)
                if advance <= max_step+1e-9:
                    end = j
                    if not admitted and advance < min_step:
                        short_leg = True
                        queue.append((j,distance+1,heading or step,end,False))
                        continue
                elif not admitted:
                    clipped_leg = True
                    continue
            if j not in reached:
                reached.add(j)
                queue.append((j,distance+1,heading or step,end,True))
    if target is None:
        if len(reached) == 1 and (short_leg or clipped_leg):
            reason = "no_leg_above_controller_tolerance" if short_leg else "step_below_grid_spacing"
            return {**result, "reason":reason}
        return {**result, "state":"PARTIAL", "reason":"no_new_reachable_frontier"}
    leg = [g.center(i) for i in range(start+direction,goal+direction,direction)]
    return {**result, "state":"WAYPOINT", "reason":"reachable_frontier", "goal":leg[-1],
            "path":[list(pose_xy), *leg], "frontier":g.center(target),"potential_unknown_cells":best[1]}
