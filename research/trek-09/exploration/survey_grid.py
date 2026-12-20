"""SDD-139 AC-2. Sensor-only mapping and read-only ROAM proposals for a local Tool.

The caller pairs and freshness-checks /scan with odometry and owns motion,
reconciliation and serial access. This provider has no access to the simulator.
"""
from array import array
import hashlib
import json
import math
import os
from pathlib import Path

from edge_contracts.occupancy import Grid, clearance_mask, finite, save_map
from exploration.frontier import plan_frontier
from exploration.survey_route import plan_route
from navigation.grid_corridor import segment_admitted

VERSION = "1.1.0"
RES = .18
RADIUS = .90
HORIZON = 8.1  # 1-degree returns still separated by less than a cell
SENSOR_X, SENSOR_Y = -.011, -.02329
MAX_CELLS = 262144
FRINGE = 13  # match the planner's unknown gain window at this resolution


def check(ok, message):
    if not ok:
        raise ValueError(message)


def xy(point):
    return isinstance(point, (tuple, list)) and len(point) == 2 and all(finite(x) for x in point)


def encoded(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False, sort_keys=True).encode("utf8")


def _rays(pose, ranges, *, measured_hits=None):
    """A hit wins over any crossing rays in this acquisition. Never fill between beams."""
    x, y, yaw = pose["x"], pose["y"], pose["yaw"]
    delay = (pose["scan_ns"]-pose["stamp_ns"])/1e9
    v, w = pose.get("v", 0), pose.get("w", 0)
    clear, hits = set(), set()
    for i, measured in enumerate(ranges):
        # Sensor starts at +x, 20 slices per sweep. The LaserScan reorders
        # the azimuth bins to start at -pi. Deskew with measured twist only.
        azimuth = (180+i) % 360
        dt = delay + .005*(azimuth//18)
        theta = yaw+w*dt
        c, s = math.cos(theta), math.sin(theta)
        u = (x+v*dt*math.cos(yaw+w*dt/2)+SENSOR_X*c-SENSOR_Y*s)/RES+.5
        z = (y+v*dt*math.sin(yaw+w*dt/2)+SENSOR_X*s+SENSOR_Y*c)/RES+.5
        a = theta+math.radians(azimuth)
        dx, dy = math.cos(a), math.sin(a)
        if measured <= HORIZON:
            hits.add((math.floor(u+dx*measured/RES), math.floor(z+dy*measured/RES)))
            if measured_hits is not None:
                measured_hits.append(((u-.5)*RES+dx*measured, (z-.5)*RES+dy*measured))
        # A clipped long ray supports a local free prefix, not a wall at the
        # cutoff. Leave the untraced area unknown, including floor returns.
        length = min(HORIZON, measured-.5*RES)
        for _ in range(max(0, math.floor(2*length/RES)+1)):
            clear.add((math.floor(u), math.floor(z)))
            u += .5*dx
            z += .5*dy
    return clear-hits, hits


def _extent(cells):
    xs, ys = zip(*cells)
    left, bottom = min(xs)-FRINGE, min(ys)-FRINGE
    w, h = max(xs)-left+1+FRINGE, max(ys)-bottom+1+FRINGE
    check(max(w, h) <= 4096 and w*h <= MAX_CELLS, "grid capacity")
    return left, bottom, w, h


def _bounds(raw):
    x, y, _ = raw["origin"]
    return [x, y, x+raw["width"]*RES, y+raw["height"]*RES]


def _crop(raw, a, b):
    res = raw["resolution"]
    ox,oy = raw["origin"][:2]
    w,h = raw["width"],raw["height"]
    def span(u,v,o,limit):
        return (max(0,math.floor((min(u,v)-4-o)/res)), min(limit,math.ceil((max(u,v)+4-o)/res)))
    left,right = span(a[0],b[0],ox,w)
    lo,hi = span(a[1],b[1],oy,h)
    cells = [cell for j in range(lo,hi) for cell in raw["cells"][j*w+left:j*w+right]]
    return dict(raw,width=right-left,height=hi-lo,origin=[ox+left*res,oy+lo*res,0.],cells=cells)


def prefix(path, budget):
    result = [path[0]]
    for a, b in zip(path, path[1:]):
        d = math.dist(a, b)
        if budget >= d:
            result.append(b)
            budget -= d
        else:
            if budget > 1e-6:
                result.append([x+(y-x)*budget/d for x, y in zip(a, b)])
            break
    return result


class SurveyGrid:
    """One odometry epoch, one serial writer. Fresh scans are required after restart."""

    def __init__(self, root):
        self.file = Path(root)/"survey-grid.json"
        self.cells = {}
        self.epoch = None
        self.revision = self.scan_ns = 0
        self.stops = []
        self.live = False
        self._ranges = None
        self._hits = ()
        self._clearance = None
        if self.file.exists():
            self._load()

    def _load(self):
        archive = json.loads(self.file.read_bytes())
        check(isinstance(archive, dict) and isinstance(archive.get("state"), dict)
              and "sha256" in archive, "grid checksum")
        state = archive["state"]
        check(hashlib.sha256(encoded(state)).hexdigest() == archive["sha256"], "grid checksum")
        check(state["version"] == VERSION and state["resolution"] == RES and state["epoch"],
              "invalid grid version or epoch")
        self.epoch, self.scan_ns, self.revision = state["epoch"], state["scan_ns"], state["revision"]
        self.stops = state["stops"]
        check(len(self.stops) <= 4096 and all(xy(p) for p in self.stops), "bad history")
        for i, j, confidence in state["cells"]:
            check(all(type(v) is int for v in (i, j, confidence)) and 0 <= confidence <= 3,
                  "invalid cell")
            self.cells[i, j] = confidence
        check(len(self.cells) == len(state["cells"]), "duplicate cell")
        Grid(self.raw())

    def save(self):
        check(self.cells, "empty map")
        state = dict(version=VERSION, resolution=RES, epoch=self.epoch, revision=self.revision,
                     scan_ns=self.scan_ns, stops=self.stops,
                     cells=[[i, j, n] for (i, j), n in self.cells.items()])
        digest = hashlib.sha256(encoded(state)).hexdigest()
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        with tmp.open("wb") as f:
            f.write(encoded(dict(state=state, sha256=digest)))
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.file)
        return digest

    def observe(self, pose, ranges):
        check(isinstance(pose, dict) and isinstance(pose.get("epoch"), str) and pose["epoch"]
              and self.epoch in (None, pose["epoch"]), "odometry epoch changed")
        check(all(finite(pose.get(k)) for k in ("x", "y", "yaw"))
              and all(finite(pose.get(k, 0)) for k in ("v", "w")), "invalid odometry")
        check(all(type(pose.get(k)) is int and pose[k] > 0 for k in ("stamp_ns", "scan_ns"))
              and abs(pose["stamp_ns"]-pose["scan_ns"]) <= 250_000_000, "unpaired scan")
        check(isinstance(ranges, (list, tuple)) and len(ranges) == 360
              and all(finite(d) and .05 <= d <= 20 for d in ranges), "invalid scan")
        check(pose["scan_ns"] >= self.scan_ns, "out-of-order scan")
        if pose["scan_ns"] == self.scan_ns:
            if self._ranges is not None and self._ranges != tuple(ranges):
                self.live = False
                raise ValueError("scan conflict")
            return False
        hits = []
        clear, occupied = _rays(pose, ranges, measured_hits=hits)
        check(clear or occupied, "no observation")
        # Check the proposed map extent before mutating the retained state.
        _extent(self.cells.keys() | clear | occupied)
        # One hit blocks immediately. Require three newer independent clear
        # observations of the same cell to remove a past obstacle.
        for cell in clear:
            self.cells[cell] = max(0, self.cells.get(cell, 0)-1)
        for cell in occupied:
            self.cells[cell] = 3
        self.epoch, self.scan_ns = pose["epoch"], pose["scan_ns"]
        self.revision += 1
        self.live = True
        self._ranges = tuple(ranges)
        self._hits = tuple(hits)
        self._clearance = None
        point = [pose["x"], pose["y"]]
        if not self.stops or math.dist(self.stops[-1], point) > .35:
            self.stops = (self.stops+[point])[-4096:]
        return True

    def raw(self, *, compact=False):
        check(self.cells, "empty map")
        left, bottom, w, h = _extent(self.cells)
        # Internal Grid accepts signed int8 directly. Keep the JSON-compatible
        # list for exports and the existing public raw() contract.
        values = (array("b", [-1]) if compact else [-1]) * (w*h)
        for (i, j), n in self.cells.items():
            values[i-left+(j-bottom)*w] = 100 if n else 0
        return dict(width=w, height=h, frame="odom", resolution=RES,
                    origin=[(left-.5)*RES, (bottom-.5)*RES, 0.], cells=values)

    def summary(self):
        occupied = sum(n > 0 for n in self.cells.values())
        return dict(version=VERSION, revision=self.revision, scan_ns=self.scan_ns, epoch=self.epoch,
                    resolution=RES, footprint_radius=RADIUS, known_cells=len(self.cells),
                    free_cells=len(self.cells)-occupied, occupied_cells=occupied,
                    known_m2=round(len(self.cells)*RES**2, 3))

    def export(self, destination, operation_id):
        return save_map(destination, self.raw(), metadata=dict(**self.summary(), robot_id="xlerobot",
                        calibration_id="sdd139-laser-link", stamp_ns=self.scan_ns, operation_id=operation_id,
                        state="PARTIAL", reason="bounded_local_observations"))

    def clearance(self):
        """Read-only grid and inflated mask for this scan, invalidated by observe()."""
        check(self.live, "current scan required")
        if self._clearance is None:
            grid = Grid(self.raw(compact=True))
            self._clearance = grid, memoryview(clearance_mask(grid, RADIUS)[0]).toreadonly()
        return self._clearance

    def admitted(self, path):
        if not self.live or not path or not all(xy(point) for point in path):
            return False
        grid, safe = self.clearance()
        if len(path) == 1:
            return segment_admitted(path[0], path[0], grid, safe.__getitem__)
        return all(segment_admitted(a, b, grid, safe.__getitem__) for a, b in zip(path, path[1:]))

    def _start(self, pose):
        check(self.live and pose["epoch"] == self.epoch and pose["scan_ns"] == self.scan_ns,
              "current scan required")
        return [pose["x"], pose["y"]]

    def current_scan(self, pose):
        """Deskewed measured hits in odometry metres. Never reconstructed from storage."""
        self._start(pose)
        check(self._ranges is not None, "current scan required")
        return self._hits

    def route(self, pose, goal_xy, *, local=False, via=()):
        """Optional bounded search around a local view. Always recheck on the full grid."""
        start = self._start(pose)
        check(xy(goal_xy), "invalid goal")
        if local:
            grid, _ = self.clearance()
            raw = dict(frame=grid.frame, resolution=grid.resolution, width=grid.width,
                       height=grid.height, origin=[grid.ox, grid.oy, grid.yaw], cells=grid.cells)
        else:
            raw = self.raw()
        # Keep the ROAM search bound. Long revisits use measured subgoals and
        # overlapping map windows, then revalidate the entire joined route.
        goal = list(goal_xy)
        count = math.ceil(math.dist(start,goal)/16)
        check(not via or (local and count == 1 and len(via) <= 2 and all(xy(p) for p in via)
                          and all(math.dist(start,p) <= HORIZON for p in via)), "invalid local via")
        anchors = [start,*via]
        for i in range(1,count):
            ideal = [x+(y-x)*i/count for x,y in zip(start,goal)]
            options = sorted(self.stops,key=lambda p:math.dist(ideal,p))
            point = next((p for p in options if math.dist(ideal,p)<=3 and self.admitted([p])),None)
            if point is None:
                anchors = [start]
                break
            anchors.append(point)
        anchors.append(goal)
        points = [start]
        for a,b in zip(anchors,anchors[1:]):
            tile = _crop(raw,a,b) if local or len(anchors)>2 else raw
            result = plan_route(dict(published_grid=tile, live_grid=tile, pose=a, goal=b,
                                     bounds=_bounds(tile), footprint_radius=RADIUS, max_step=.65,
                                     execution_mode="continuous_path", clearance_margin_m=.12))
            check(result["state"] == "WAYPOINT", result["reason"])
            points.extend(result["through_points"][1:])
        check(2 <= len(points) <= 256 and self.admitted(points), "route outside observed clearance")
        return dict(path=points, goal=points[-1], length=math.fsum(map(math.dist, points, points[1:])),
                    source="roam_global", legs=len(anchors)-1, revision=self.revision, scan_ns=self.scan_ns)

    def explore(self, pose, meters=5):
        check(finite(meters) and .2 <= meters <= 20, "invalid travel budget")
        start = self._start(pose)
        raw = self.raw()
        grid = Grid(raw)
        # Final braking and pivoting can change the instantaneous yaw by tens of
        # degrees. Use the last measured approach as a preference only. Live
        # scans still use the actual yaw and the full clearance check below.
        bearing = pose["yaw"]
        for prev in reversed(self.stops):
            if math.dist(prev,start) >= min(3.5, meters):
                bearing = math.atan2(start[1]-prev[1],start[0]-prev[0])
                break
        c, s = math.cos(bearing), math.sin(bearing)
        # Prioritize the current open corridor before accepting a side branch.
        # Only suppress out-of-sector UNKNOWN candidates. No cell becomes free,
        # and the admission map used by A* never contains this temporary mask.
        focus = raw["cells"].copy()
        for i, cell in enumerate(grid.cells):
            if cell < 0:
                x, y = grid.center(i)
                u, v = x-start[0], y-start[1]
                if u*c+v*s < min(meters, HORIZON/2) or abs(v*c-u*s) > RADIUS:
                    focus[i] = 100
        reason = "no reachable frontier"
        for name, layer in (("forward", dict(raw, cells=focus)), ("all", raw)):
            chosen = plan_frontier(layer, start, bounds=_bounds(raw), footprint_radius=RADIUS,
                                   min_step=.2, max_step=meters, visited=self.stops)
            if chosen["state"] != "WAYPOINT":
                reason = chosen["reason"]
                continue
            target = chosen["frontier"]
            # Prefer a straight approach only if every chord remains admitted
            # and the selected frontier is directly ahead of this observation.
            a, b = target[0]-start[0], target[1]-start[1]
            forward = a*c+b*s
            aligned = [start[0]+meters*c, start[1]+meters*s]
            if (name == "forward" and forward >= meters and abs(a*s-b*c) <= RADIUS
                    and self.admitted([start, aligned])):
                target = aligned
            try:
                result = self.route(pose, target)
            except ValueError as exc:
                reason = str(exc)
                continue
            path = prefix(result["path"], meters)
            length = math.fsum(map(math.dist, path, path[1:]))
            if length < .19 or not self.admitted(path):
                reason = "frontier approach too short or obstructed"
                continue
            return dict(result, path=path, goal=path[-1], length=length, source="roam_frontier",
                        frontier=chosen["frontier"], potential_unknown_cells=chosen["potential_unknown_cells"],
                        sector=name, bearing=bearing)
        raise ValueError(reason)
