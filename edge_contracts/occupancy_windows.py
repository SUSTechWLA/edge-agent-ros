"""Accumulate ordered occupancy windows on one fixed, bounded ROS lattice."""
import hashlib
import json
import math
import re

from edge_contracts.occupancy import Grid


MAX_CELLS = 262144
MAX_SIDE = 4096
CELL_EPSILON = 0.0001
SCOPE_FIELDS = {"environment", "robot_id", "map_id", "epoch", "clock_domain", "calibration_id"}


def require(predicate, code):
    if not predicate:
        raise ValueError(code)


def scope(value):
    require(isinstance(value, dict) and set(value) == SCOPE_FIELDS, "map.identity_invalid")
    for field in SCOPE_FIELDS:
        item = value[field]
        require(isinstance(item, str) and 1 <= len(item) <= 200 and item.isprintable()
                and item.strip() == item, "map.identity_invalid")
    return dict(value)


def fingerprint(grid):
    header = [grid.frame, grid.width, grid.height, grid.resolution, grid.ox, grid.oy, grid.yaw]
    h = hashlib.sha256(json.dumps(header, separators=(",", ":"), allow_nan=False).encode())
    h.update(bytes(v+1 for v in grid.cells))
    return h.hexdigest()


def coordinates(x, y):
    require(math.isfinite(x) and math.isfinite(y), "map.origin_off_lattice")
    i, j = round(x), round(y)
    require(abs(x-i) <= CELL_EPSILON and abs(y-j) <= CELL_EPSILON, "map.origin_off_lattice")
    return i, j


class OccupancyAccumulator:
    """Single ordered stream. A caller owning multiple streams must keep separate instances."""

    def __init__(self, identity):
        self._identity = scope(identity)
        self._anchor = None
        self._bounds = None
        self._frame = None
        self._resolution = None
        self._seen = {}
        self._fingerprint = None
        self.last_stamp_ns = None
        self.revision = 0

    @property
    def identity(self):
        return dict(self._identity)

    def update(self, grid, *, stamp_ns, identity):
        require(scope(identity) == self._identity, "map.identity_mismatch")
        require(type(stamp_ns) is int and 0 < stamp_ns < 2**63, "map.stamp_invalid")
        if self.last_stamp_ns is not None:
            require(stamp_ns >= self.last_stamp_ns, "map.clock_rewind")
        require(isinstance(grid, dict), "map.invalid_grid")
        try:
            g = Grid(grid)
        except (KeyError, TypeError, OverflowError, ValueError) as exc:
            raise ValueError("map.invalid_grid: "+str(exc)) from exc
        digest = fingerprint(g)
        if stamp_ns == self.last_stamp_ns:
            require(digest == self._fingerprint, "map.stamp_conflict")
            return self._delta([],0)
        anchor = self._anchor
        ox, oy = 0, 0
        if anchor is None:
            anchor = (g.ox, g.oy, g.yaw)
        else:
            require(g.frame == self._frame, "map.frame_changed")
            require(math.isclose(g.resolution,self._resolution,abs_tol=0,rel_tol=1e-7), "map.resolution_changed")
            require(abs(math.remainder(g.yaw-anchor[2],math.tau)) <= 1e-7, "map.orientation_changed")
            dx, dy = g.ox-anchor[0], g.oy-anchor[1]
            c, s = math.cos(anchor[2]), math.sin(anchor[2])
            ox, oy = coordinates((dx*c+dy*s)/self._resolution,(-dx*s+dy*c)/self._resolution)
        require(max(math.ulp(g.ox),math.ulp(g.oy)) <= g.resolution*CELL_EPSILON, "map.origin_precision")
        x0, y0, x1, y1 = ox, oy, ox+g.width, oy+g.height
        if self._bounds is not None:
            ax, ay, bx, by = self._bounds
            x0, y0, x1, y1 = min(ax,x0), min(ay,y0), max(bx,x1), max(by,y1)
        w, h = x1-x0, y1-y0
        require(w<=MAX_SIDE and h<=MAX_SIDE and w*h<=MAX_CELLS, "map.capacity")
        # All validation is complete. Only cells observed in this window are updated.
        changed = []
        new_cells = 0
        for index, value in enumerate(g.cells):
            if value < 0:
                continue
            y, x = divmod(index,g.width)
            key = ox+x, oy+y
            if value != self._seen.get(key):
                new_cells += key not in self._seen
                self._seen[key] = value
                changed.append([key[0],key[1],value])
        if self._anchor is None:
            self._anchor, self._frame, self._resolution = anchor, g.frame, g.resolution
        self._bounds = x0,y0,x1,y1
        self.last_stamp_ns = stamp_ns
        self.revision += 1
        self._fingerprint = digest
        return self._delta(changed,new_cells)

    def _delta(self, changes, new_cells):
        return {"stamp_ns":self.last_stamp_ns, "revision":self.revision, "frame":self._frame,
                "origin":list(self._anchor), "resolution":self._resolution, "bounds":list(self._bounds),
                "changes":changes, "known_cells":len(self._seen), "identity":self.identity,
                "new_cells":new_cells,"changed_cells":len(changes)-new_cells}

    def snapshot(self):
        require(self.revision > 0, "map.empty")
        xmin, ymin, xmax, ymax = self._bounds
        w, h = xmax-xmin, ymax-ymin
        cells = [-1]*(w*h)
        for (x,y), value in self._seen.items():
            cells[(y-ymin)*w+x-xmin] = value
        x, y, yaw = self._anchor
        c, s = math.cos(yaw), math.sin(yaw)
        res = self._resolution
        return {"frame":self._frame,"width":w,"height":h,"resolution":res,
                "origin":[x+res*(xmin*c-ymin*s),y+res*(xmin*s+ymin*c),yaw],"cells":cells}

    @property
    def last_input_digest(self):
        return self._fingerprint

    @classmethod
    def from_snapshot(cls, grid, *, identity, stamp_ns, last_input_digest):
        """Resume the caller's durable grid without mistaking it for the last raw window."""
        require(isinstance(last_input_digest, str) and re.fullmatch("[0-9a-f]{64}", last_input_digest),
                "map.invalid_last_input_digest")
        result = cls(identity)
        result.update(grid, stamp_ns=stamp_ns, identity=identity)
        result._fingerprint = last_input_digest
        return result
