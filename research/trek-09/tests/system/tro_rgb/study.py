"""Paired visual acquisition under revised search orders. SDD-173."""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random
import sys
from time import perf_counter

from navigation.open_floor import sign_reader
from tests.system.tro_mission.run import Controller
from tests.system.tro_mission.world import EDITS, SEARCH, TEXT, Station, digest, require, wire
from .camera import capture, layout, METHODS, REGIMES

ROOT = Path(__file__).resolve().parents[3]
SEEDS = range(173000, 173032)
SAMPLES = dict(oracle=(), first=(0,), repeat=(0, 1), shift=(0, 2))


def sources():
    files = [Path(__file__), Path(__file__).with_name("camera.py"), ROOT/"navigation/open_floor/sign_reader.py",
             ROOT/"navigation/open_floor/continuation.py", ROOT/"tests/system/tro_mission/world.py",
             ROOT/"tests/system/tro_mission/run.py", ROOT/"edge_contracts/open_floor.py"]
    return {f.relative_to(ROOT).as_posix(): sha256(f.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for f in files}


def pixels(reader, seed, regime):
    scene, chosen = layout(seed)
    objects = {e["node"]: e for e in scene["entities"]}
    table = {}
    for node in scene["edges"]:
        images = []
        for i in range(3):
            frame = capture(seed, node, objects.get(node), chosen, regime, i)
            images.append([sha256(frame.tobytes()).hexdigest(), reader.read(frame)])
        table[node] = images
    return table


def step_input(sim, table, arm, visited):
    view = sim.view()
    node = view["here"]
    if node in visited:
        view["entities"] = []
    elif arm == "oracle":
        view["entities"] = [e for e in view["entities"] if e["node"] == node]
    else:
        view["entities"] = sign_reader.combine(node, [(i, node, table[node][i][1]) for i in SAMPLES[arm]])
    visited.add(node)
    return view


def trial(table, seed, regime, edit, arm):
    task = f"rgb-{seed}-{regime}-{int(edit)}-{arm}"
    scene, _ = layout(seed)
    ctrl = Controller("trek", task, TEXT[SEARCH], scene["site"])
    sim = Station(scene, task)
    visited = set()
    r = dict(task=task, seed=seed, regime=regime, arm=arm, edit=edit, inputs=[], receipts=[],
             query=None, amendment=None, report=None, halt=None, world=digest(scene))
    try:
        for i in range(180):
            view = step_input(sim, table, arm, visited)
            r["inputs"].append(view)
            cmd = ctrl.step(view)
            if "report" in cmd:
                r["report"] = cmd["report"]
                return r
            sim.accept(cmd, int(edit and i > 0))
            if i == 0 and edit:
                ctrl.edit(EDITS[SEARCH][0])
                r["amendment"] = EDITS[SEARCH][0]
            result = sim.effect()
            r["receipts"].append(result)
            if i == 0 and edit:
                ctrl.restore()
                r["query"] = ctrl.s["pending"]["operation_id"]
                result = sim.query(r["query"])
            ctrl.record("effect", result)
        r["halt"] = "budget"
    except ValueError as error:
        r["halt"] = str(error)
    return r


def score(table, r):
    scene, _ = layout(r["seed"])
    require(r["world"] == digest(scene), "world")
    sim = Station(scene, r["task"])
    edit = r["edit"]
    require(r["amendment"] == (EDITS[SEARCH][0] if edit else None), "instruction")
    require(r["query"] == (r["task"]+"/1" if edit else None), "reconciliation")
    expected = {v["id"] for v in scene["entities"] if not edit or v["group"] != "red"}
    observed, visited, found = set(), set(), {}
    duplicate = moves = 0
    for i, view in enumerate(r["inputs"]):
        require(step_input(sim, table, r["arm"], visited) == view, "image_binding")
        observed.update(v["id"] for v in view["entities"])
        if i >= len(r["receipts"]):
            require(i == len(r["inputs"]) - 1, "unpaired")
            break
        effect = r["receipts"][i]
        c = effect["command"]
        require(c["kind"] in ("move", "search", "charge") and
                c["operation_id"] == f'{r["task"]}/{i+1}', "identity")
        sim.accept(c, int(edit and i > 0))
        require(sim.effect() == effect, "witness")
        if c["kind"] == "move":
            moves += 1
        if c["kind"] == "search":
            ident = c["entity"]
            require(ident in observed, "unseen")
            duplicate += int(ident in found)
            found[ident] = dict(kind="search", operation_id=c["operation_id"],
                                event_id=effect["event_id"], value=ident, review=False)
    require(len(r["receipts"]) == sim.frame and len(r["inputs"]) <= 180, "incomplete")
    wanted = dict(items=found, position="0", frame=sim.frame, revision=int(edit),
                  site=scene["site"], coordinate_frame="station")
    ok = (not r["halt"] and r["report"] == wanted and sim.here == "0" and not duplicate
          and set(found) == expected and visited == set(scene["edges"])
          and len(r["inputs"]) == sim.frame+1)
    return Counter(total=1, delivered=int(ok), wrong_report=int(not ok and r["report"] is not None),
                   blocked=int(r["halt"] is not None), missed=len(expected-set(found)),
                   extra=len(set(found)-expected), duplicates=duplicate, moves=moves,
                   frames=len(visited)*len(SAMPLES[r["arm"]]))


def summarize(rows, seeds=SEEDS):
    data = {}
    require(len(rows) == len(seeds)*len(REGIMES), "incomplete_panel")
    for block, (seed, regime) in zip(rows, product(seeds, REGIMES)):
        require(len(block["orders"]) == 8, "missing_arm")
        for r, (edit, arm) in zip(block["orders"], product((False, True), METHODS)):
            require((r["seed"], r["regime"], r["edit"], r["arm"]) == (seed, regime, edit, arm)
                    and r["task"] == f"rgb-{seed}-{regime}-{int(edit)}-{arm}", "pair")
            data[seed, regime, edit, arm] = score(block["images"], r)
    report = {}
    for regime, edit in product(REGIMES, (False, True)):
        result = {}
        for arm in METHODS:
            total = Counter()
            for seed in seeds:
                total.update(data[seed, regime, edit, arm])
            result[arm] = dict(total)
        diffs = [data[s, regime, edit, "shift"]["delivered"] -
                 data[s, regime, edit, "repeat"]["delivered"] for s in seeds]
        rng = random.Random(173)
        means = sorted(sum(rng.choices(diffs, k=len(diffs)))/len(diffs) for _ in range(10000))
        result["shift_minus_repeat"] = dict(win=diffs.count(1), loss=diffs.count(-1),
                                             interval=[means[249], means[9749]])
        report[f"{regime}-{int(edit)}"] = result
    return report


def generate(reader, seeds=SEEDS):
    for seed, regime in product(seeds, REGIMES):
        table = pixels(reader, seed, regime)
        yield dict(images=table, orders=[trial(table, seed, regime, edit, arm)
                                         for edit, arm in product((False, True), METHODS)])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["run", "review", "regenerate", "pilot"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-rgb")
    args = parser.parse_args()
    raw = args.directory/"records.json.gz"
    report = args.directory/"summary.json"
    start = perf_counter()
    if args.action != "review":
        sys.path.insert(0, str(args.deps))
        import cv2
        import numpy as np
        require((cv2.__version__, np.__version__) == ("4.12.0", "2.2.6"), "dependencies")
        cv2.setNumThreads(1)
        seeds = range(173900, 173904) if args.action == "pilot" else SEEDS
        inputs = sources()
        rows = list(generate(sign_reader.Reader(), seeds))
        require(inputs == sources(), "changed")
        bundle = wire(dict(sources=inputs, rows=rows))
        if args.action == "regenerate":
            require(bundle == gzip.decompress(raw.read_bytes()), "reproduction")
        else:
            args.directory.mkdir(exist_ok=False, parents=True)
            raw.write_bytes(gzip.compress(bundle, mtime=0))
            result = dict(summary=summarize(rows, seeds), sha256=sha256(raw.read_bytes()).hexdigest(),
                          seconds=perf_counter()-start)
            report.write_text(json.dumps(result, indent=2)+"\n", encoding="utf8")
            print(result)
            return
    archive = json.loads(gzip.decompress(raw.read_bytes()))
    saved = json.loads(report.read_bytes())
    require(saved["sha256"] == sha256(raw.read_bytes()).hexdigest()
            and archive["sources"] == sources() and summarize(archive["rows"]) == saved["summary"], "drift")
    print("Verified", len(archive["rows"])*8, "orders")


if __name__ == "__main__":
    main()
