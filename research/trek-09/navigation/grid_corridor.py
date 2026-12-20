"""Shared grid admission for read-only planning and independent pre-dispatch checks."""
import math

from edge_contracts.occupancy import Grid, clearance_mask
from edge_contracts.semantic_costmap import monotonic_cell_admitted, semantic_hold_required


def covered(points, grid, admitted):
    x, y = zip(*points)
    x0, x1 = math.floor(min(x) - 1e-9), math.floor(max(x) + 1e-9)
    y0, y1 = math.floor(min(y) - 1e-9), math.floor(max(y) + 1e-9)
    return (0 <= x0 <= x1 < grid.width and 0 <= y0 <= y1 < grid.height
            and all(admitted(i + j * grid.width) for j in range(y0, y1 + 1) for i in range(x0, x1 + 1)))


def segment_admitted(start, end, grid, admitted):
    # A closed box around each subsegment includes corner-touching cells.
    a, b = grid.local(start), grid.local(end)
    steps = max(1, math.ceil(2 * math.dist(a, b)))
    step = [(w - v) / steps for v, w in zip(a, b)]
    previous = a
    for i in range(1, steps + 1):
        current = [v + i * d for v, d in zip(a, step)]
        if not covered((previous, current), grid, admitted):
            return False
        previous = current
    return True


def _positive_obstacle_free(grid, radius_m):
    """True where no positively occupied cell (>0) lies within square radius_m."""
    w, h = grid.width, grid.height
    pad = math.ceil(radius_m / grid.resolution)
    if pad <= 0:
        return bytearray(cell <= 0 for cell in grid.cells)
    from edge_contracts.fast_grid_native import native_positive_obstacle_free
    native_clear = native_positive_obstacle_free(grid.cells, w, h, pad)
    if native_clear is not None:
        return native_clear
    stride = w + 1
    prefix = [0] * (stride * (h + 1))
    for y in range(h):
        row_sum = 0
        for x in range(w):
            row_sum += grid.cells[y * w + x] > 0
            prefix[(y + 1) * stride + x + 1] = prefix[y * stride + x + 1] + row_sum
    clear = bytearray(w * h)
    for y in range(h):
        top = max(0, y - pad) * stride
        bottom = min(h, y + pad + 1) * stride
        for x in range(w):
            left = max(0, x - pad)
            right = min(w, x + pad + 1)
            clear[y * w + x] = (
                prefix[bottom + right] - prefix[top + right] - prefix[bottom + left] + prefix[top + left] == 0
            )
    return clear


def route_admission(published_grid, live_grid, bounds, radius, deferred, *, semantic=None,
                    allow_live_window=False, outside_live_free=False):
    published, current = Grid(published_grid), Grid(live_grid)
    def geometry(g):
        return g.frame, g.width, g.height, g.resolution, g.ox, g.oy, g.yaw
    same_geom = geometry(published) == geometry(current)
    if not same_geom:
        if not allow_live_window or published.frame != current.frame:
            raise ValueError("exploration.map_geometry_changed")
    clear, _ = clearance_mask(published, radius)
    if same_geom:
        live = _positive_obstacle_free(current, radius) if outside_live_free else clearance_mask(current, radius)[0]
    else:
        live_mask = _positive_obstacle_free(current, radius) if outside_live_free else clearance_mask(current, radius)[0]
        live = bytearray(len(published.cells))
        for idx in range(len(published.cells)):
            j = current.index(published.center(idx))
            live[idx] = live_mask[j] if j >= 0 else (1 if outside_live_free else 0)
    x0, y0, x1, y1 = bounds

    def safe(i):
        geom_ok = i >= 0 and clear[i] and live[i]
        if semantic is not None:
            if not monotonic_cell_admitted(
                geom_ok,
                risk=semantic["risk"][i] if 0 <= i < len(semantic["risk"]) else 1.0,
                traversable=semantic["traversable"][i] if 0 <= i < len(semantic["traversable"]) else 0.0,
                steppable=semantic["steppable"][i] if "steppable" in semantic and 0 <= i < len(semantic["steppable"]) else 1.0,
                stale=semantic["stale"],
                risk_block=semantic["risk_block"],
                min_traversable=semantic["min_traversable"],
                min_steppable=semantic.get("min_steppable", 0.0),
                ttl_expired_policy=semantic.get("ttl_expired_policy", "fallback"),
            ):
                return False
        elif not geom_ok:
            return False
        x, y = published.center(i)
        return (x0+radius <= x <= x1-radius and y0+radius <= y <= y1-radius
                and all(math.dist((x, y), region["center"]) > region["radius"]+radius for region in deferred))
    if semantic_hold_required(semantic):
        safe.fast_mask = bytearray(published.width * published.height)
        return published, safe
    from edge_contracts.fast_grid_native import native_roam_admit_mask
    sem_active = semantic is not None and not semantic["stale"]
    native_mask = native_roam_admit_mask(
        clear_mask=clear,
        live_mask=live,
        w=published.width,
        h=published.height,
        resolution=published.resolution,
        ox=published.ox,
        oy=published.oy,
        yaw=published.yaw,
        bounds=bounds,
        radius=radius,
        sem_risk=semantic["risk"] if sem_active else None,
        sem_traversable=semantic["traversable"] if sem_active else None,
        sem_steppable=semantic.get("steppable") if sem_active else None,
        sem_active=sem_active,
        risk_block=semantic["risk_block"] if sem_active else 0.80,
        min_traversable=semantic["min_traversable"] if sem_active else 0.35,
        min_steppable=semantic.get("min_steppable", 0.0) if sem_active else 0.0,
        deferred=deferred or (),
    )
    if native_mask is not None:
        safe.fast_mask = native_mask
    elif not deferred and (semantic is None or semantic["stale"]) and abs(published.yaw) < 1e-9:
        n_cells = published.width * published.height
        # Fast C-speed bitwise AND over bytearrays via arbitrary-precision int (0.02 ms for 57,600 cells)
        comb = bytearray(
            (int.from_bytes(clear, "little") & int.from_bytes(live, "little")).to_bytes(n_cells, "little")
        )
        w, h, res = published.width, published.height, published.resolution
        ox, oy = published.ox, published.oy
        min_ix = max(0, min(w, math.ceil((x0 + radius - ox) / res - 0.5 - 1e-12)))
        max_ix = max(0, min(w, math.floor((x1 - radius - ox) / res - 0.5 + 1e-12) + 1))
        min_iy = max(0, min(h, math.ceil((y0 + radius - oy) / res - 0.5 - 1e-12)))
        max_iy = max(0, min(h, math.floor((y1 - radius - oy) / res - 0.5 + 1e-12) + 1))
        if min_iy > 0:
            comb[: min_iy * w] = b"\x00" * (min_iy * w)
        if max_iy < h:
            comb[max_iy * w :] = b"\x00" * ((h - max_iy) * w)
        if min_ix > 0 or max_ix < w:
            left_z = b"\x00" * min_ix
            right_z = b"\x00" * (w - max_ix)
            for ry in range(min_iy, max_iy):
                row_off = ry * w
                if min_ix > 0:
                    comb[row_off : row_off + min_ix] = left_z
                if max_ix < w:
                    comb[row_off + max_ix : row_off + w] = right_z
        safe.fast_mask = comb
    return published, safe
