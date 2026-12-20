"""SDD-169. Frozen synthetic inputs and independent continuous clearance judge."""
import math
import random
from collections import deque

DEV = (101, 102)
TEST = tuple(range(169001, 169033))
QUERIES = {"old": (2, 0), "new": (4, 2), "mixed": (4, 0)}
BASE = ("fresh", "prior", "updated", "cache_only")
OPEN = BASE + ("restored", "p28", "p29", "p30", "p31", "p32", "p32_no", "shuffled", "recent")
CONDITIONS = ("open", "detour", "closed", "unknown", "epoch", "corrupt")
W, H, R = 52, 38, .5


def design(seed):
    rows = [(q, c, a) for q in QUERIES for c in CONDITIONS for a in (OPEN if c == "open" else BASE)]
    random.Random(seed + 1000000).shuffle(rows)
    return rows


def cell(point):
    return tuple(math.floor(x / R) for x in point)


def centre(x, y):
    return [(x + .5)*R, (y + .5)*R]


def layout(seed):
    rng = random.Random(seed)
    trail = [centre(6 + 9*j, rng.randrange(14, 22)) for j in range(5)]
    # Forward-only demonstrations, including curved approaches to each stop.
    legs = {}
    for i, (a, b) in enumerate(zip(trail, trail[1:])):
        bend = rng.choice((-1, 1))*rng.uniform(.15, .75)
        path = []
        for k in range(13):
            t = k/12
            path.append([round(a[0]+(b[0]-a[0])*t, 6), round(a[1]+(b[1]-a[1])*t+4*t*(1-t)*bend, 6)])
        legs[f"leg-{i}"] = path
    for i in range(32):
        legs[f"other-{i}"] = [centre(6+i, 5), centre(7+i, 5)]
    cells = [0]*(W*H)
    for _ in range(75):
        x, y = rng.randrange(W), rng.randrange(H)
        dx, dy = rng.choice(((1, 0), (0, 1)))
        for j in range(rng.randint(1, 9)):
            u, v = x+dx*j, y+dy*j
            if u < W and v < H:
                cells[u+v*W] = 100
    # Reserve the forward trail, a separate lower passage and three connectors.
    corridor = [cell(p) for leg in legs.values() for p in leg]
    corridor.extend((x, 5) for x in range(6, 43))
    for p in trail[::2]:
        x, y = cell(p)
        corridor.extend((x, v) for v in range(5, y+1))
    for x, y in corridor:
        for v in range(y-3, y+4):
            for u in range(x-3, x+4):
                cells[u+v*W] = 0
    grid = dict(width=W, height=H, frame="map", resolution=R, origin=[0, 0, 0], cells=cells)
    return dict(seed=seed, grid=grid, trail=trail, legs=legs, epoch=f"map-{seed}")


def challenge(data, query, condition):
    grid = data["grid"]
    if condition not in ("detour", "closed", "unknown"):
        return grid
    x = 33 if query == "new" else 15
    cells = grid["cells"][:]
    for y in range(12, 25) if condition == "detour" else range(H):
        cells[x+y*W] = -1 if condition == "unknown" else 100
    return dict(grid, cells=cells)


def free_space(grid):
    """Explicit square dilation, independent of production integral sums."""
    pad = math.ceil(.90/R)
    free = {(x, y) for y in range(pad, H-pad) for x in range(pad, W-pad)}
    for i, occupancy in enumerate(grid["cells"]):
        if occupancy:
            for x in range(i%W-pad, i%W+pad+1):
                for y in range(i//W-pad, i//W+pad+1):
                    free.discard((x, y))
    return free


def connected(free, a, b):
    """Four-neighbour reachability suffices with closed corner contacts forbidden."""
    if cell(a) not in free:
        return False
    seen = {cell(a)}
    todo = deque(seen)
    while todo:
        x, y = todo.popleft()
        if (x, y) == cell(b):
            return True
        for p in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
            if p in free and p not in seen:
                seen.add(p)
                todo.append(p)
    return False


def intersects(a, b, x, y):
    """Closed line segment / closed cell intersection, including corner contacts."""
    t0, t1 = 0., 1.
    for p, q, k in zip(a, b, (x, y)):
        low, high = k*R, (k+1)*R
        if p == q:
            if not low <= p <= high:
                return False
        else:
            enter, leave = sorted(((low-p)/(q-p), (high-p)/(q-p)))
            t0, t1 = max(t0, enter), min(t1, leave)
    return t0 <= t1


def valid(free, path, start, goal):
    if not isinstance(path, list) or not 2 <= len(path) <= 256 or path[0] != start or path[-1] != goal:
        return False
    if any(not isinstance(p, list) or len(p) != 2 or
           any(type(v) not in (float, int) or not math.isfinite(v) for v in p) for p in path):
        return False
    for a, b in zip(path, path[1:]):
        if not 0 < math.dist(a, b) <= .650001:
            return False
        xs, ys = [range(math.ceil(min(s, t)/R)-1, math.floor(max(s, t)/R)+1) for s, t in zip(a, b)]
        for x in xs:
            for y in ys:
                if (x, y) not in free and intersects(a, b, x, y):
                    return False
    return True
