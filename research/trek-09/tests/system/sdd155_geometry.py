"""SDD-156. Export local SVG floor outlines and the three audited SDD-152 routes.

The default output is plain JSON. --review reads the assignment as text and never
loads JavaScript. All coordinates are original SDD-155 grid-cell centres.
"""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from tests.system.sdd152_building import review as review_trials
from tests.system.sdd155_world import FINGERPRINT, Floor

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = "docs/evidence/sdd152/buildings.json"
PREFIX = "window.TREK_MAP = "
DESCRIPTION = {
    "atrium": "E2 从室外充电桩出发，依次核验前台、车间和实验室。原仓库站取消。",
    "detour": "Hall 前往车间时临时封路，原路线未执行。绕行比撤回的路线多 13.2 m。",
    "recharge": "W2 在前台判断余量不足，返回桩位补能，恢复同号操作后回到前台再去车间。",
}


def corners(points):
    """Omit straight-line intermediate cells. Retain reversals and endpoints."""
    out = []
    for p in points:
        if len(out) >= 2:
            a, b = out[-2:]
            if ((a[0] == b[0] == p[0] and (b[1]-a[1])*(p[1]-b[1]) > 0)
                    or (a[1] == b[1] == p[1] and (b[0]-a[0])*(p[0]-b[0]) > 0)):
                out.pop()
        out.append(p)
    return out


def trace(points):
    line = corners(points)
    rebuilt = [line[0]]
    for (x, y), (a, b) in zip(line, line[1:]):
        n = abs(a-x) + abs(b-y)
        if not n or (a != x and b != y):
            raise ValueError("non_cardinal_leg")
        rebuilt.extend([[x+(a-x)*k//n, y+(b-y)*k//n] for k in range(1, n+1)])
    if rebuilt != points:
        raise ValueError("lost_grid_step")
    return dict(points=line, metres=(len(points)-1)/10)


def contours(cells):
    """Walk exposed cell boundaries with interior on the left, including hole boundaries."""
    edges = defaultdict(set)
    for x, y in cells:
        if (x, y-1) not in cells:
            edges[x, y].add((x+1, y))
        if (x+1, y) not in cells:
            edges[x+1, y].add((x+1, y+1))
        if (x, y+1) not in cells:
            edges[x+1, y+1].add((x, y+1))
        if (x-1, y) not in cells:
            edges[x, y+1].add((x, y))

    paths = []
    rows = defaultdict(list)
    while edges:
        start = p = min(edges)
        q = min(edges[p])
        ring = [start]
        while True:
            edges[p].remove(q)
            if not edges[p]:
                del edges[p]
            ring.append(q)
            if q == start:
                break
            dx, dy = q[0]-p[0], q[1]-p[1]
            p = q
            # At a diagonal contact, turn left to keep the adjacent islands separate.
            options = [(p[0]-dy, p[1]+dx), (p[0]+dx, p[1]+dy), (p[0]+dy, p[1]-dx)]
            q = next(o for o in options if o in edges[p])
        line = corners(ring)
        # Subtract half a cell so that integer coordinates remain cell centres.
        path = f"M{start[0]-.5} {start[1]-.5}"
        for (x, y), (u, v) in zip(line, line[1:]):
            if x == u:
                for row in range(min(y, v), max(y, v)):
                    rows[row].append(x)
            if (u, v) != start:
                path += f"H{u-.5}" if y == v else f"V{v-.5}"
        paths.append(path + "Z")

    # Independent even/odd scan-line fill of the simplified rings.
    rebuilt = set()
    for y, crossings in rows.items():
        xs = sorted(crossings)
        if len(xs) % 2:
            raise ValueError("open_ring")
        for left, right in zip(xs[::2], xs[1::2]):
            rebuilt.update((x, y) for x in range(left, right))
    if rebuilt != cells:
        raise ValueError("floor_mismatch")
    return "".join(paths)


def scene(trial):
    key = trial["scene"]
    f = Floor(key)
    masks = {name: {(x, y) for y, row in enumerate(f.grid) for x, v in enumerate(row) if v == kind}
             for name, kind in (("indoor", "."), ("outdoor", "~"), ("blocked", "#"))}
    masks["restricted"] = {p for p in masks["indoor"] | masks["outdoor"] if not f.clear(p, "open")}
    floor = {name: contours(cells) for name, cells in masks.items()}
    legs = []
    withdrawn = barrier = None
    for i, record in enumerate(trial["checkpoint"]["records"], 1):
        info = dict(stage=i, place=record["place"], op=record["operation_id"])
        if "withdrawn" in record:
            withdrawn = dict(**info, **trace(record["withdrawn"]))
            barrier = dict(stage=i, points=[[15, 55], [145, 55]], d="M14.5 54.5H145.5V55.5H14.5Z")
            if not any(15 <= x <= 145 and y == 55 for x, y in record["withdrawn"]):
                raise ValueError("wrong_closure")
        for leg in record["legs"]:
            legs.append(dict(**info, kind=leg["kind"], **trace(leg["path"])))
    world = trial["world"]
    if round(sum(leg["metres"] for leg in legs), 1) != world["metres"]:
        raise ValueError("distance_mismatch")
    if key == "detour" and (world["detour_steps"] != 132 or barrier["stage"] != 2):
        raise ValueError("changed_detour")
    return dict(building=f.building, description=DESCRIPTION[key], floor=floor, targets=f.targets,
                legs=legs, withdrawn=withdrawn, barrier=barrier, metres=world["metres"],
                stations=[dict(name=s["place"], result=s["observation"]["outcome"])
                          for s in trial["mission"]["stations"]],
                checkpoint_sha256=trial["checkpoint_sha256"])


def render():
    source = (ROOT / ARCHIVE).read_bytes()
    archive = json.loads(source)
    review_trials(archive)
    scenes = {t["scene"]: scene(t) for t in archive["trials"] if t["complete"]}
    if set(scenes) != set(DESCRIPTION):
        raise ValueError("missing_scene")
    data = dict(schema="trek.floor_geometry.v1", source=ARCHIVE,
                source_sha256_lf=sha256(source.replace(b"\r\n", b"\n")).hexdigest(), fixture=FINGERPRINT,
                cell_m=.1, width=161, height=146, viewBox="-0.5 -0.5 161 146",
                transform="translate(0 145) scale(1 -1)",
                projection="楼栋首层局部坐标，左下格心为 (0,0)，x 向右，y 向上。每格 10 cm，轮廓精确到半格边界。"
                           "地面用 evenodd，restricted 是叠加禁入区。每个 leg 的 points 只省略同向直线中间点，"
                           "charge 仅一格。Hall 路障自第 2 段开始生效。",
                scenes=scenes)
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def review(path, expected):
    text = path.read_text(encoding="utf-8").rstrip("\n")
    if not text.startswith(PREFIX) or not text.endswith(";"):
        raise ValueError("unexpected_assignment")
    raw = text[len(PREFIX):-1]
    if json.loads(raw) != json.loads(expected) or raw != expected:
        raise ValueError("geometry_mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--review", type=Path, help="Check the literal window.TREK_MAP assignment")
    action.add_argument("--javascript", type=Path, help="Write a new JavaScript data file")
    action.add_argument("--create", type=Path, help="Write a new plain JSON file")
    args = parser.parse_args()
    raw = render()
    if args.review:
        review(args.review, raw)
        print("Verified E2, Hall and W2 floor masks, route cells and distances.")
    elif args.javascript or args.create:
        with (args.javascript or args.create).open("x", encoding="utf-8", newline="\n") as output:
            output.write((PREFIX + raw + ";" if args.javascript else raw) + "\n")
    else:
        print(raw)


if __name__ == "__main__":
    main()
