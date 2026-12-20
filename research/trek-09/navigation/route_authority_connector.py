"""Optional SDD-102 start connector for fixed-radius holonomic occupancy-grid candidates."""
import math

from edge_contracts.occupancy import Grid, clearance_mask
from navigation.grid_corridor import segment_admitted
from navigation.route_authority import ENDPOINT_TOLERANCE_M, PlannerFailure


def connect_grid_start(path, observed_start, grid_data, radius):
    """Return a new candidate preserving all planner poses, plus a checkable connector receipt."""
    if not path:
        raise PlannerFailure("candidate_empty")
    grid = Grid(grid_data)
    gap = math.dist(observed_start, path[0])
    limit = math.sqrt(2) * grid.resolution
    info = {"connector_gap_m": gap, "connector_limit_m": limit, "start_connector_added": False}
    if gap <= ENDPOINT_TOLERANCE_M:
        return path, info
    if gap > limit:
        raise PlannerFailure("connector_too_long", info)
    clear, _ = clearance_mask(grid, radius)
    if not segment_admitted(observed_start, path[0], grid, clear.__getitem__):
        raise PlannerFailure("connector_without_clearance", info)
    return [list(observed_start), *path], {**info, "start_connector_added": True}
