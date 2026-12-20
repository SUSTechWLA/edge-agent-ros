"""SDD-176 AC-5. One external station, one composite ledger, one final verdict."""
from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import gzip
import json
import sys

from navigation.open_floor.composite import Session
from navigation.open_floor.journal import Journal
from tests.system.tro_mission.world import Station, require, digest, wire
from .layouts import BUILDINGS, PUBLIC, ROOT
from .run import identity

ORDERS = {"甲": ["arrive", "search", "map", "inspect"], "乙": ["arrive", "map", "search", "inspect"]}
ARMS = ("normal", "restart", "unknown", "ungated")


def plan():
    for site, area in product(BUILDINGS, ORDERS):
        arms = list(ARMS)
        Random(f"176-composite-{site}-{area}").shuffle(arms)
        for arm in arms:
            yield dict(building=site, area=area, arm=arm)


def constraints(area, arm):
    order = ORDERS[area]
    if arm == "ungated":
        return dict(arrive=[], map=["arrive"], search=[], inspect=[])
    return {stage:order[max(0,i-1):i] for i,stage in enumerate(order)}


def fixture(graph, building, read):
    rng = Random(176100 + BUILDINGS.index(building))
    nodes = sorted(set(graph["edges"])-{"0"}, key=int)
    rng.shuffle(nodes)
    objects, outcomes, samples = [], {}, {}
    for i, key in enumerate(("desk", "甲", "乙")):
        node = nodes[i]
        objects.append(dict(id=key, node=node, group=key, role="arrive" if i == 0 else "map"))
        if i > 0:
            x, y = graph["points"][node]
            samples[node] = [[a,b,read(x+4*a, y+4*b)] for a,b in product(range(-2,3), repeat=2)]
    count = len(graph["edges"])//4
    for i, role in enumerate(("search", "inspect")):
        for j in range(count):
            key = f"{role}-{j}"
            node = nodes[3+i*count+j]
            objects.append(dict(id=key, node=node, role=role, group="marker" if i == 0 else "meeting"))
            if i:
                outcomes[key] = rng.choice(("clear", "occupied", "unknown", "closed"))
    return dict(site="composite-"+digest(graph)[:16], edges=graph["edges"], entities=objects,
                outcomes=outcomes, patches=samples)


def local(station):
    view = station.view()
    view["entities"] = [v for v in view["entities"] if v["node"] == station.here]
    return view


def trial(world, p, folder):
    task = digest(["176-comp", p])[:20]
    sim = Station(world, task)
    actual = constraints(p["area"], p["arm"])
    row = dict(plan=p, task=task, world=digest(world), dependencies=actual, views=[], receipts=[],
               lookup=None, report=None, halt=None, check=None)
    with TemporaryDirectory(dir=folder) as temp:
        path = Path(temp)/"ledger.db"
        db = Journal(path)
        try:
            session = Session(db, task, task+"-trace", "station-1")
            session.request("start", "start", site=world["site"], area=p["area"], dependencies=actual)
            for i in range(2049):
                view = local(sim)
                row["views"].append(view)
                cmd = session.request(f"d{i}", "step", view=view)
                if "report" in cmd:
                    row["report"] = cmd["report"]
                    break
                sim.accept(cmd, 0)
                effect = sim.effect()
                row["receipts"].append(effect)
                if cmd["kind"] == "map" and p["arm"] != "normal":
                    db.close()
                    db = Journal(path)
                    session = Session(db, task, task+"-trace", "station-1")
                    old = session.read()["pending"]
                    replay = session.request(f"d{i}", "step", view=view)
                    require(replay.get("replayed") and replay["pending"] == old and "kind" not in replay,
                            "reissue")
                    # Simulate a station endpoint with no available receipt without losing world truth.
                    effect = None if p["arm"] == "unknown" else sim.query(old)
                    row["lookup"] = dict(operation=old, received=digest(effect) if effect else None,
                                         replay=replay)
                    if effect is None:
                        try:
                            session.request("early", "step", view=local(sim))
                        except ValueError as err:
                            row["check"] = str(err)
                        row["halt"] = "unresolved"
                        break
                session.request(f"a{i}", "ack", witness=effect)
            else:
                row["halt"] = "budget"
        except (ValueError, KeyError, TypeError) as err:
            row["halt"] = str(err)
        finally:
            try:
                row["status"] = session.read()
                events = db.events(task)
                row["journal"] = dict(count=len(events), head=events[-1]["event_id"])
            finally:
                db.close()
    return row


def sources(source):
    fixed = identity(source)
    require(fixed == json.loads((PUBLIC/"summary.json").read_bytes())["identity"], "original")
    files = ["navigation/open_floor/composite.py", "navigation/open_floor/journal.py",
             "edge_contracts/trace_content.py", "tests/system/tro_buildings/composition.py"]
    fixed = dict(fixed, composite={p:sha256((ROOT/p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                                   for p in files})
    return fixed


def worlds(source, deps):
    sys.path.insert(0, str(deps))
    import cv2
    import numpy as np
    require((cv2.__version__, np.__version__) == ("4.12.0", "2.2.6"), "dependencies")
    graphs = json.loads((source/"graphs.json").read_bytes())
    for building in BUILDINGS:
        img = cv2.imread(str(source/"source"/f"{building}_layout.png"), cv2.IMREAD_GRAYSCALE)
        yield building, fixture(graphs[building], building, lambda x,y:int(img[y,x] < 250))


def run(source, folder, deps, check):
    start = sources(source)
    if not check:
        folder.mkdir(parents=True, exist_ok=False)
    for name, world in worlds(source, deps):
        rows = [trial(world,p,folder) for p in plan() if p["building"] == name]
        require(start == sources(source), "drift")
        data = wire(dict(identity=start, rows=rows))
        path = folder/(name+".json.gz")
        if check:
            require(data == gzip.decompress(path.read_bytes()), "reproduction")
        else:
            with path.open("xb") as f:
                f.write(gzip.compress(data, mtime=0))
        print(name, [(r["plan"]["arm"], len(r["receipts"]), r["halt"]) for r in rows], flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-rgb")
    args = parser.parse_args()
    run(args.source, args.folder, args.deps, args.check)
