"""Optional, in-process recovery after a frontier search returns no waypoint.

A single caller owns one instance per static coordinate frame. No permissions,
map writes, planner replacement or implicit cross-process restoration.
"""
from collections import deque

from edge_contracts.occupancy import Grid, clearance_mask


class Revisit:
    """Return one known-safe step on the observed trail, or wait for a new sample."""

    def __init__(self):
        self._geometry = None
        self._previous = None
        self._vantages = {}
        self._trail = {}

    def update(self, raw, pose, radius, *, exhausted):
        """Receive all observations, including ticks when a frontier exists.

        The caller must ensure the current pose and live footprint are measured.
        No waypoint is returned for an exhausted or disconnected return path.
        """
        grid = Grid(raw)
        geometry = (grid.width, grid.height, grid.resolution, grid.ox, grid.oy, grid.yaw, grid.frame)
        if grid.width*grid.height > 4096 or self._geometry not in (None, geometry):
            raise ValueError("revisit_grid_changed")
        here = grid.index(pose)
        if here < 0:
            raise ValueError("revisit_pose")
        safe, _ = clearance_mask(grid, radius)
        if not safe[here]:
            raise ValueError("revisit_unsafe_origin")
        previous = self._previous
        if previous is not None and previous != here and previous not in grid.neighbors(here):
            raise ValueError("revisit_discontinuity")
        if previous is not None:
            for i, value in enumerate(grid.cells):
                if value == 0:
                    self._vantages.pop(i, None)
                elif value > 0 and self._cells[i] == 0:
                    self._vantages[i] = here
        self._geometry, self._previous, self._cells = geometry, here, tuple(grid.cells)
        self._trail.setdefault(here, set())
        if previous is not None and previous != here:
            self._trail[previous].add(here)
            self._trail[here].add(previous)
        if not exhausted or not self._vantages:
            return None
        # Never cross a previously traversed edge unless both ends still have clearance.
        goals = set(self._vantages.values())
        queue = deque([(here, None)])
        seen = {here}
        while queue:
            p, first = queue.popleft()
            if p in goals:
                return grid.center(first) if first is not None else None
            for i in sorted(self._trail[p]):
                if safe[i] and i not in seen:
                    seen.add(i)
                    queue.append((i, i if first is None else first))
        return None
