"""Convert the four Halmstad layout rasters to connected station graphs (SDD-176)."""
from argparse import ArgumentParser
from collections import deque
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen
import json
import sys

from tests.system.tro_mission.world import require, wire, distances

ROOT = Path(__file__).resolve().parents[3]
PUBLIC = ROOT / "docs/evidence/tro-buildings"
SOURCE = json.loads((PUBLIC / "source.json").read_bytes())
BUILDINGS = ("E5", "F5", "HIH", "KPT4A")
STRIDE, TILE = 4, 24


def load_source(folder, fetch=False):
    """Only fetch the allow-listed public inputs. Do not execute any upstream scripts."""
    base = folder / "source"
    if fetch:
        base.mkdir(parents=True, exist_ok=False)
    for name, entry in SOURCE["files"].items():
        dest = base / name
        if fetch:
            url = ("https://raw.githubusercontent.com/saeedghsh/Halmstad-Robot-Maps/"
                   + SOURCE["commit"] + "/" + entry["path"])
            with urlopen(url, timeout=30) as response:
                data = response.read(1024 * 1024)
            require(sha256(data).hexdigest() == entry["sha256"], "download_hash")
            dest.write_bytes(data)
        require(sha256(dest.read_bytes()).hexdigest() == entry["sha256"], "source_hash")
    return base


def neighbours(p):
    x, y = p
    return ((x-1, y), (x, y-1), (x+1, y), (x, y+1))


def partition(cells, width):
    """Connected components within a tile. No graph edge can cross an occupied cell."""
    pending, parts = set(cells), []
    for cell in sorted(cells):
        if cell not in pending:
            continue
        part = {cell}
        pending.remove(cell)
        queue = deque([cell])
        while queue:
            x, y = queue.popleft()
            for other in neighbours((x, y)):
                if (other in pending and x//width == other[0]//width and y//width == other[1]//width):
                    part.add(other)
                    pending.remove(other)
                    queue.append(other)
        parts.append(part)
    return parts


def centre(part):
    n = len(part)
    a, b = sum(x for x, _ in part), sum(y for _, y in part)
    return min(part, key=lambda p: ((n*p[0]-a)**2 + (n*p[1]-b)**2, p))


def pixel(p):
    return [p[0]*STRIDE+2, p[1]*STRIDE+2]


def build(img):
    import cv2
    import numpy as np
    free = (img >= 250).astype(np.uint8)
    mask = cv2.erode(free, np.ones((5, 5), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
    ys, xs = np.nonzero(mask[2::STRIDE, 2::STRIDE])
    lattice = set(zip(xs.tolist(), ys.tolist()))
    components = partition(lattice, max(img.shape))
    main = max(components, key=len)
    parts = partition(main, TILE)
    dock = centre(main)
    parts.sort(key=lambda part: dock not in part)
    owners, points, branch = {}, {}, {}
    for i, part in enumerate(parts):
        source = centre(part)
        points[str(i)] = pixel(source)
        branch[source] = [source]
        pending = deque([source])
        while pending:
            cell = pending.popleft()
            owners[cell] = i
            for other in neighbours(cell):
                if other in part and other not in branch:
                    pending.append(other)
                    branch[other] = branch[cell] + [other]
    crossings = {}
    for p, a in owners.items():
        for q in neighbours(p):
            b = owners.get(q, -1)
            if a < b:
                item = (len(branch[p]) + len(branch[q]) - 1, p, q)
                crossings[a, b] = min(crossings.get((a, b), item), item)
    paths, edges = {}, {node: {} for node in points}
    for (a, b), (cost, p, q) in sorted(crossings.items()):
        edges[str(a)][str(b)] = edges[str(b)][str(a)] = cost
        paths[f"{a}:{b}"] = [pixel(pt) for pt in branch[p]+branch[q][::-1]]
    stats = dict(nodes=len(points), links=len(paths), radius=max(distances(edges).values()),
                 edge_max=max(len(path)-1 for path in paths.values()), stride_px=STRIDE, tile_px=TILE*STRIDE,
                 shape=list(img.shape), free_pixels=int(free.sum()), candidates=len(lattice),
                 reachable=len(main), components=len(components), metres_per_pixel=None)
    return dict(points=points, edges=edges, paths=paths, summary=stats)


def verify(graph, img):
    edges, pts, paths = (graph[k] for k in ("edges", "points", "paths"))
    require(set(pts) == set(edges) == set(distances(edges)), "connectivity")
    seen = set()
    for a, row in edges.items():
        for b, cost in row.items():
            require(edges[b][a] == cost and a != b, "symmetric")
            if int(a) > int(b):
                continue
            key = a+":"+b
            seen.add(key)
            path = paths[key]
            require(len(path)-1 == cost and path[0] == pts[a] and path[-1] == pts[b], "bad_path")
            for (x, y), (u, v) in zip(path, path[1:]):
                require(sorted([abs(x-u), abs(y-v)]) == [0, STRIDE], "jump")
                # Validate the entire segment plus a two-pixel margin on the original raster.
                x0, x1 = min(x, u)-2, max(x, u)+3
                y0, y1 = min(y, v)-2, max(y, v)+3
                require(0 <= x0 < x1 <= img.shape[1] and 0 <= y0 < y1 <= img.shape[0]
                        and img[y0:y1, x0:x1].min() >= 250, "wall")
    require(seen == set(paths), "extra_path")


def prepare(folder, deps, action):
    sys.path.insert(0, str(deps))
    import cv2
    import numpy as np
    require((cv2.__version__, np.__version__) == ("4.12.0", "2.2.6"), "dependencies")
    cv2.setNumThreads(1)
    base = load_source(folder, action == "fetch")
    package = {}
    for name in BUILDINGS:
        img = cv2.imread(str(base / f"{name}_layout.png"), cv2.IMREAD_GRAYSCALE)
        package[name] = graph = build(img)
        verify(graph, img)
        print(name, graph["summary"])
    notice = ("Halmstad Robot Maps, Copyright (C) Saeed Gholami Shahbandi.\n"
              + SOURCE["repository"]+"/tree/"+SOURCE["commit"]+"\n"
              + "Unmodified inputs, preferred SVG sources, attribution and GNU GPL v3: source/.\n"
              + "Adaptation on 2026-12-20: thresholding, 4-pixel lattice, subdivision into connected "
                "tiles, station graph and route witnesses. Derived data provided under GNU GPL v3.\n"
              + "Reproduction source: tests/system/tro_buildings/ in the accompanying repository.\n")
    for name, data in [("graphs.json", wire(package)), ("NOTICE.txt", notice.encode())]:
        path = folder / name
        if action == "check":
            require(path.read_bytes() == data, "layout_changed")
        else:
            with path.open("xb") as f:
                f.write(data)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["fetch", "build", "check"])
    p.add_argument("folder", type=Path)
    p.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-rgb")
    args = p.parse_args()
    prepare(args.folder, args.deps, args.action)
