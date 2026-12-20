"""SDD-167. New maps for E3; private geometry stays on the simulator side."""
from collections import deque
from contextlib import nullcontext
from functools import lru_cache
from itertools import product
import math
from random import Random
from unittest.mock import patch

from edge_contracts.occupancy import Grid, clearance_mask
from exploration import frontier, survey_strategy
from navigation.open_floor.revisit import Revisit


WIDTH, HEIGHT, RES = 25, 19, .5
LIMIT, SIGHT = 96, 5
ARMS = ("nearest", "no_rays", "trek")
SCENES = ("static", "reopen")
SEEDS = range(167000, 167064)
FRESH_SEEDS = range(168000, 168064)
CONFIRM_ARMS = ("nearest", "trek", "nearest_revisit", "trek_revisit")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def design(confirm=False):
    return product(FRESH_SEEDS, SCENES, CONFIRM_ARMS) if confirm else product(SEEDS, SCENES, ARMS)


@lru_cache(maxsize=64)
def layout(seed):
    """A random spanning tree and, for the second stratum, extra links."""
    rng = Random(seed)
    rooms = [(x, y) for x in range(3, WIDTH, 6) for y in range(3, HEIGHT, 6)]
    start, *targets = rng.sample(rooms, 4)
    walls = {(x, y) for x in range(WIDTH) for y in range(HEIGHT) if x % 6 == 0 or y % 6 == 0}
    edges = [(p, q) for p in rooms for q in rooms if math.dist(p, q) == 6]
    rng.shuffle(edges)
    component = {p: i for i, p in enumerate(rooms)}
    selected, dormant = [], []
    for a, b in edges:
        u, v = component[a], component[b]
        if u == v:
            dormant.append((a, b))
        else:
            selected.append((a, b))
            component = {p: u if c == v else c for p, c in component.items()}
    if seed % 1000 >= 32:
        selected.extend(e for e in dormant if rng.random() < .5)
    incident = []
    for a, b in selected:
        x, y = (a[0]+b[0])//2, (a[1]+b[1])//2
        gap = frozenset((x + i*(a[0] == b[0]), y + i*(a[1] == b[1])) for i in (-1, 0, 1))
        walls.difference_update(gap)
        if start in (a, b):
            incident.append(gap)
    return start, tuple(targets), frozenset(walls), rng.choice(incident), len(selected)


RAYS = {}
for dx, dy in product(range(-SIGHT, SIGHT+1), repeat=2):
    if dx*dx + dy*dy <= SIGHT**2:
        n = max(abs(dx), abs(dy))
        RAYS[dx, dy] = [(round(dx*i/n), round(dy*i/n)) for i in range(1, n)]


def visible(pose, walls):
    """A wall is visible, cells beyond it are not."""
    x, y = pose
    for (dx, dy), ray in RAYS.items():
        q = x+dx, y+dy
        if (0 <= q[0] < WIDTH and 0 <= q[1] < HEIGHT and
                not any((x+i, y+j) in walls for i, j in ray)):
            yield q


def nearest(body):
    """Same one-cell motion, frontier band, footprint and visited exclusions as E3."""
    grid = Grid(body["grid"])
    cells = grid.cells
    safe, pad = clearance_mask(grid, body["footprint_radius"])
    start = grid.index(body["pose"])
    if not safe[start]:
        return None
    ignore = {grid.index(p) for p in body["visited"]} | {start}
    # Expand from the first free cells adjacent to unknowns, through free cells.
    band = {i for i, v in enumerate(cells) if v == 0 and any(cells[j] < 0 for j in grid.neighbors(i))}
    ring = band.copy()
    for _ in range(2*pad+1):
        ring = {j for i in ring for j in grid.neighbors(i) if cells[j] == 0 and j not in band}
        band.update(ring)
    candidates = band - ignore
    seen, queue = {start}, deque([(start, 0, None)])
    best = None
    while queue:
        i, d, first = queue.popleft()
        if best is not None and d > best[0]:
            break
        if i in candidates:
            best = min(best or (d, i, first), (d, i, first))
        for j in grid.neighbors(i):
            if safe[j] and j not in seen:
                seen.add(j)
                queue.append((j, d+1, j if first is None else first))
    return grid.center(best[2]) if best else None


def center(p):
    return [(v+.5)*RES for v in p]


def select(arm, cells, pose, visited, recovery):
    body = dict(grid=dict(frame="odom", resolution=RES, width=WIDTH, height=HEIGHT,
                          origin=[0, 0, 0], cells=cells.copy()),
                pose=center(pose), bounds=[0, 0, WIDTH*RES, HEIGHT*RES],
                max_step=RES, footprint_radius=.28, visited=[center(p) for p in visited])
    if arm.startswith("nearest"):
        goal = nearest(body)
        exhausted = goal is None
    else:
        answer = survey_strategy.frontier(body)
        goal = answer["goal"]
        exhausted = answer["state"] == "PARTIAL" and answer["reason"] == "no_new_reachable_frontier"
    if recovery:
        revisit = recovery.update(body["grid"], body["pose"], body["footprint_radius"], exhausted=exhausted)
        if exhausted:
            goal = revisit
    if goal is None:
        return None
    q = [math.floor(v/RES) for v in goal]
    require(goal == center(q), "off_center_proposal")
    return q


def admitted(p, q, cells, walls):
    x, y = q
    return (abs(x-p[0])+abs(y-p[1]) == 1 and 0 < x < WIDTH-1 and 0 < y < HEIGHT-1
            and all(cells[j*WIDTH+i] == 0 and (i, j) not in walls
                    for i in (x-1, x, x+1) for j in (y-1, y, y+1)))


def trial(seed, scene, arm, replay=None):
    """Replay uses simulator observations and stored proposals only, never the planner."""
    p, targets, static, gate, links = layout(seed)
    first_seen = [None]*len(targets)
    cells, visited, proposals = [-1]*(WIDTH*HEIGHT), [], []
    recovery = Revisit() if replay is None and arm.endswith("_revisit") else None
    closed_seen = reopened_seen = False
    # Isolated, single-threaded experiment only. No production ablation switch.
    context = (patch.object(frontier, "_open_directions", lambda *_: 0)
               if arm == "no_rays" and replay is None else nullcontext())
    with context:
        for tick in range(LIMIT+1):
            closed = scene == "reopen" and 1 <= tick < 20
            walls = static | gate if closed else static
            for x, y in visible(p, walls):
                cells[y*WIDTH+x] = 100 if (x, y) in walls else 0
                if (x, y) in targets:
                    idx = targets.index((x, y))
                    if first_seen[idx] is None:
                        first_seen[idx] = tick
                if (x, y) in gate:
                    closed_seen |= closed
                    reopened_seen |= closed_seen and not closed
            if None not in first_seen or tick == LIMIT:
                status = "found" if None not in first_seen else "timeout"
                break
            if replay is None:
                step = select(arm, cells, p, visited, recovery)
            else:
                require(tick < len(replay["proposals"]), "missing_decision")
                step = replay["proposals"][tick]
            proposals.append(step)
            if step is None:
                continue
            require(type(step) is list and len(step) == 2 and all(type(v) is int for v in step), "bad_step")
            if not admitted(p, step, cells, walls):
                status = "unsafe"
                break
            p = tuple(step)
            visited.append(p)
    result = dict(seed=seed, scene=scene, arm=arm, links=links, status=status,
                  first_seen=first_seen, steps=len(proposals), waits=proposals.count(None),
                  closed_seen=closed_seen, reopened_seen=reopened_seen, proposals=proposals)
    require(replay is None or result == replay, "incorrect_discovery_trace")
    return result
