"""SDD-122. Offline A* and local scan simulation on the operator's anonymized LAS grid."""
import argparse
from hashlib import sha256
from heapq import heappop, heappush
import json
import math
from pathlib import Path

TARGET = Path(__file__).resolve().parents[2] / "evidence/sdd122/route.json"
SOURCE = "85acbacd34b70a268224f58841b6e8b85e86a06e5588322aebe492e4d28e384f"
ORDER = {"plaza.open_square":"广场", "avenue.tree_canopy":"林荫道",
         "courtyard.building_gate":"庭院", "junction.north_hub":"北路口"}


def project(folder):
    """Export a crop around the original XLeRobot fixture lanes, never absolute coordinates."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from perception.las_field_importer import RealLasFieldTwinData
    t = RealLasFieldTwinData(folder)
    if sha256((folder/"occ_i8.bin").read_bytes()).hexdigest() != SOURCE or t.res != .4:
        raise ValueError("unexpected field")
    points = []
    for site, name in ORDER.items():
        x,y = t.meta["landmarks"][site]["xy"]
        # Same eastbound fixture-lane rule used when recording the manipulator observations.
        for _, dx, dy in sorted((i*i+j*j,i,j) for i in range(-15,16) for j in range(-15,16)):
            a,b = x+dx*t.res, y+dy*t.res
            if all(not t.is_occupied(a+u*.1,b+v*.1) for u in range(-5,18) for v in range(-5,6)):
                points.append(dict(name=name, id=site, xy=[int((a-t.xmin)/t.res),int((b-t.ymin)/t.res)]))
                break
        else:
            raise ValueError("no verified lane")
    cx,cy = (sum(p["xy"][k] for p in points)//4 for k in (0,1))
    left, bottom = cx-59, cy-37
    if not (0 <= left <= t.w-118 and 0 <= bottom <= t.h-74):
        raise ValueError("invalid crop")
    for p in points:
        p["xy"] = [p["xy"][0]-left,p["xy"][1]-bottom]
    grid = ["".join({-1:"?",0:".",100:"#"}[t.occ[y*t.w+x]] for x in range(left,left+118))
            for y in range(bottom,bottom+74)]
    return dict(grid=grid, stations=points, res=t.res, source_sha256=SOURCE)


def free_cells(grid, blocked):
    open_grid = {(x,y) for y,row in enumerate(grid) for x,value in enumerate(row) if value=="."} - blocked
    return {(x,y) for x,y in open_grid if all((x+i,y+j) in open_grid
            for i in (-1,0,1) for j in (-1,0,1))}


def plan(cells, start, end):
    if start not in cells or end not in cells:
        raise ValueError("endpoint blocked")
    queue, cost, parent = [(0,0,start)], {start:0}, {}
    while queue:
        _,g,p = heappop(queue)
        if g != cost[p]:
            continue
        if p == end:
            path = [end]
            while path[-1] != start:
                path.append(parent[path[-1]])
            return path[::-1]
        x,y = p
        for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
            q = x+dx,y+dy
            if q not in cells or (x,q[1]) not in cells or (q[0],y) not in cells:
                continue
            new = g + math.hypot(dx,dy)
            if new < cost.get(q,math.inf):
                parent[q],cost[q] = p,new
                heappush(queue,(new+math.dist(q,end),new,q))
    raise ValueError("route blocked")


def survey(grid, point, res):
    rays = []
    for k in range(72):
        angle = k*math.tau/72
        for i in range(1,61):
            x,y = (round(a+i*.25*b) for a,b in zip(point,(math.cos(angle), math.sin(angle))))
            if grid[y][x] != ".":
                rays.append([round(i*.25*res,2),grid[y][x]])
                break
        else:
            rays.append([6.0,"."])
    return rays


def replay(base):
    stations, grid, res = (base[k] for k in ("stations","grid","res"))
    sites = [tuple(s["xy"]) for s in stations]
    free = free_cells(grid,set())
    original = plan(free,sites[-1],sites[0])
    # Inject a local obstruction at the entrance to the narrow lane, after progress.
    stop = 4
    x,y = original[-8]
    closure = {(x,y)}
    usable = free_cells(grid,closure)
    path = original[:stop]+plan(usable,original[stop],sites[0])
    if path == original or not set(path) <= usable:
        raise ValueError("closure not resolved")
    visits = [len(path)-1]
    for a,b in zip(sites,sites[1:]):
        leg = plan(usable,a,b)
        original += plan(free,a,b)[1:]
        path += leg[1:]
        visits.append(len(path)-1)
    def length(route):
        return round(sum(map(math.dist,route,route[1:]))*res,4)
    return {k:base[k] for k in ("grid","stations","res","source_sha256")} | dict(
        schema="xle.field.replay.v1", original=original, path=path, blocked=sorted(closure),
        distance_m=length(path), original_m=length(original), stop_index=stop, visits=visits,
        scans=[survey(grid,s,res) for s in sites])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--twin",type=Path,help="Operator's existing compiled field directory")
    args = parser.parse_args()
    raw = project(args.twin) if args.twin else json.loads(TARGET.read_bytes())
    result = replay(raw)
    encoded = json.dumps(result,ensure_ascii=False,separators=(",",":"))+"\n"
    if args.twin:
        TARGET.write_text(encoded,encoding="utf8",newline="\n")
    elif encoded != TARGET.read_text(encoding="utf8"):
        raise ValueError("route changed")
    print(result["distance_m"],result["original_m"],result["visits"],result["stations"])
