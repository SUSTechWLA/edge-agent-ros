"""SDD-176. Execute the frozen SDD-168 controllers using real external layout geometry."""
from argparse import ArgumentParser
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from random import Random

from tests.system.tro_mission.run import Controller
from tests.system.tro_mission.world import SEARCH, INSPECT, EDITS, TEXT, Station, require, digest, wire
from .layouts import ROOT, BUILDINGS, STRIDE, SOURCE, load_source

METHODS = ("trek", "history_replan", "queue_only")
FAMILIES = (SEARCH, INSPECT)
LIMIT = 2048


def identity(folder):
    load_source(folder)
    files = ["navigation/open_floor/continuation.py", "edge_contracts/open_floor.py",
             "tests/system/tro_mission/run.py", "tests/system/tro_mission/world.py",
             "tests/system/tro_buildings/layouts.py", "tests/system/tro_buildings/run.py"]
    return dict(schema="trek.buildings.v1", source=digest(SOURCE), stride_px=STRIDE, limit=LIMIT,
                graphs=sha256((folder / "graphs.json").read_bytes()).hexdigest(),
                files={p:sha256((ROOT/p).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in files})


def design():
    for building, family, edit in product(BUILDINGS, FAMILIES, (False, True)):
        methods = list(METHODS)
        Random(f"176:{building}:{family}:{edit}").shuffle(methods)
        for m in methods:
            yield dict(building=building, family=family, edit=edit, method=m)


def overlay(graph, plan):
    name, family = plan["building"], plan["family"]
    rng = Random(176000 + BUILDINGS.index(name))
    edges = graph["edges"]
    nodes = rng.sample(sorted(set(edges) - {"0"}, key=int), len(edges)//2)
    groups = ("red", "blue", "green") if family == SEARCH else ("东区", "西区", "中区")
    # Randomize entity IDs independently of group to avoid encoding group in the identifier.
    numbers = rng.sample(range(len(nodes)), len(nodes))
    items = [dict(id=f"e{n}", node=node, group=groups[i%3]) for i, (n,node) in enumerate(zip(numbers, nodes))]
    outcomes = {d["id"]:rng.choice(["occupied", "clear", "closed", "unknown"]) for d in items}
    return dict(site="held-"+digest(graph)[:16], edges=edges, entities=items, outcomes=outcomes)


def trial(graph, plan):
    world = overlay(graph, plan)
    family = plan["family"]
    task = digest(plan)[:20]
    ctrl = Controller(plan["method"], task, TEXT[family], world["site"])
    sim = Station(world, task)
    row = dict(plan=plan, world=digest(world), task=task, text=TEXT[family], edit=None, recovery=None,
               inputs=[], receipts=[], report=None, halt=None)
    done = 0
    try:
        for i in range(LIMIT+1):
            view = sim.view()
            view["entities"] = [v for v in view["entities"] if v["node"] == view["here"]]
            row["inputs"].append(view)
            cmd = ctrl.step(view)
            if "report" in cmd:
                row["report"] = cmd["report"]
                break
            if i == LIMIT:
                row["halt"] = "limit"
                break
            sim.accept(cmd, int(row["edit"] is not None))
            receipt = sim.effect()
            row["receipts"].append(receipt)
            if cmd["kind"] == "move" and row["edit"] and not row["recovery"]:
                size = ctrl.restore()
                op = ctrl.s["pending"]["operation_id"]
                receipt = sim.query(op)
                row["recovery"] = dict(frame=sim.frame, query=op, result=digest(receipt), snapshot_bytes=size)
                require(receipt is not None, "unresolved")
            ctrl.record("effect", receipt)
            if cmd["kind"] in ("inspect", "search"):
                done += 1
                if done == 5 and plan["edit"]:
                    text = EDITS[family][0]
                    ctrl.edit(text)
                    row["edit"] = dict(text=text, frame=sim.frame)
    except (ValueError, KeyError, TypeError) as exc:
        row["halt"] = str(exc)
    row["reprocessed"] = ctrl.work
    return row


def run(folder, check=False):
    start = identity(folder)
    graphs = json.loads((folder/"graphs.json").read_bytes())
    for b in BUILDINGS:
        rows = [trial(graphs[b], p) for p in design() if p["building"] == b]
        archive = folder / (b+".json.gz")
        require(start == identity(folder), "drift")
        payload = wire(dict(identity=start, rows=rows))
        if check:
            require(gzip.decompress(archive.read_bytes()) == payload, "different_run")
        else:
            with archive.open("xb") as f:
                f.write(gzip.compress(payload, mtime=0))
        print(b, len(rows), "orders", sum(len(r["receipts"]) for r in rows), "actions",
              [r["halt"] for r in rows if r["halt"]], flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    run(args.folder, args.check)
