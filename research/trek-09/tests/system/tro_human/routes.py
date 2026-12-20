"""SDD-177. Route recall with speaker-disjoint queries on demonstrated routes."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random

from plugins.skill_packs.english_navigation.routes import RouteIndex
from .sources import ROOT, RXR, key, normal, require
from .walk import walk

ARMS = ("blind", "full", "ordered", "goal")
EVIDENCE = ROOT / "docs/evidence/tro-human/rechecked"
LOCK = Path(__file__).with_name("routes-lock-v2.json")
FILES = (
    "tests/system/tro_human/sources.py", "tests/system/tro_human/routes.py",
    "tests/system/tro_human/walk.py", "plugins/skill_packs/english_navigation/routes.py",
    "edge_contracts/patrol_work_order.py", "navigation/patrol_work_order_runner.py")


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def signature():
    return dict(input=RXR, baseline="f33645a", protocol=1,
                source={p: sha256((ROOT / p).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in FILES})


def data(home):
    filename = home / "rxr.jsonl.gz"
    require(sha256(filename.read_bytes()).hexdigest() == RXR, "RxR checksum")
    with gzip.open(filename, "rt", encoding="utf-8") as stream:
        english = [r for line in stream if (r := json.loads(line))["language"].startswith("en-")]
    require(all(r["split"] == "val_unseen" for r in english), "split")
    require(len({r["instruction_id"] for r in english}) == len(english) == 4551, "instruction inventory")
    demo = [r for r in english if r["language"] == "en-US"]
    held = [r for r in english if r["language"] == "en-IN"]
    a, b = [{r["annotator_id"] for r in source} for source in (demo, held)]
    require(len(a) == 40 and len(b) == 90 and not a & b, "speakers")
    require(not {normal(r["instruction"]) for r in demo} & {normal(r["instruction"]) for r in held}, "overlap")
    locations = sorted({(r["scan"], node) for r in demo for node in r["path"]})
    nodes = {k: i for i, k in enumerate(locations)}
    scans = {s: i for i, s in enumerate(sorted({r["scan"] for r in demo}))}

    def positions(record):
        return tuple(nodes[record["scan"], n] for n in record["path"])

    inventory = {r["path_id"]: positions(r) for r in demo}
    require(len(set(inventory.values())) == len(inventory) == len(demo) == 1517, "demo routes")
    require(Counter(r["path_id"] for r in held) == {k: 2 for k in inventory}, "query count")
    routes = [(positions(r), r["instruction"]) for r in demo]
    queries = []
    for i, r in enumerate(held, 1):
        route = positions(r)
        require(route == inventory[r["path_id"]], "reference mismatch")
        queries.append((dict(number=i, scene=scans[r["scan"]], ref=list(route), text=key(r["instruction"])),
                        r["instruction"]))
    return routes, queries, dict(demo_speakers=len(a), query_speakers=len(b), overlap=0, scans=len(scans))


def edges_of(routes):
    return {(x, y) for path in routes for x, y in zip(path, path[1:])}


def task(index, arm):
    return f"route-{index}-{arm}"


def run(home):
    demonstrations, queries, meta = data(home)
    index = RouteIndex(demonstrations)
    edges = edges_of(path for path, _ in demonstrations)
    revision = sha256(encode(sorted(edges))).hexdigest()
    rows = []
    for ref, text in queries:
        start = ref["ref"][0]
        predictions = index.propose(start, text)
        row = dict(ref)
        for arm in ARMS:
            row[arm] = walk(task(ref["number"], arm), start, predictions[arm], edges, revision)
        rows.append(row)
        if len(rows) % 500 == 0:
            print("evaluated", len(rows), flush=True)
    return dict(protocol=signature(), rows=rows, source=meta, revision=revision)


def prefix(x, y):
    return next((i for i, (a, b) in enumerate(zip(x, y)) if a != b), min(len(x), len(y))) - 1


def exact(r, arm):
    return int(r[arm]["checked"] and r[arm]["route"] == r["ref"])


def count(rows):
    out = dict(n=len(rows), paths=len({tuple(r["ref"]) for r in rows}), scenes=len({r["scene"] for r in rows}),
               expected_steps=sum(len(r["ref"]) - 1 for r in rows))
    for arm in ARMS:
        out[arm] = dict(
            exact=sum(exact(r, arm) for r in rows),
            endpoint=sum(r[arm]["route"][-1] == r["ref"][-1] for r in rows),
            prefix_steps=sum(prefix(r["ref"], r[arm]["route"]) for r in rows),
            dispatched=sum(r[arm]["dispatched"] for r in rows), sealed=sum(r[arm]["sealed"] for r in rows),
            checked=sum(r[arm]["checked"] for r in rows),
            queries=sum(len(r[arm]["queried"]) for r in rows))
    return out


def compare(rows, first, second):
    paired = Counter(f"{exact(r, first)}{exact(r, second)}" for r in rows)
    scenes = defaultdict(list)
    for r in rows:
        scenes[r["scene"]].append(exact(r, first) - exact(r, second))
    sums = [(len(x), sum(x)) for x in scenes.values()]
    rng = random.Random(177)
    draws = []
    for _ in range(10000):
        sample = [rng.choice(sums) for _ in sums]
        draws.append(sum(i[1] for i in sample) / sum(i[0] for i in sample))
    draws.sort()
    return dict(paired=paired, delta=(paired["10"] - paired["01"]) / len(rows),
                cluster_interval=[draws[249], draws[9749]])


def summarize(doc, home=None):
    require(doc["protocol"] == signature() == json.loads(LOCK.read_bytes()), "frozen source changed")
    rows = doc["rows"]
    require(len(rows) == 3034 and len({r["scene"] for r in rows}) == 11, "missing query")
    routes = Counter(tuple(r["ref"]) for r in rows)
    require(len(routes) == 1517 and set(routes.values()) == {2}, "unpaired routes")
    require(all(len(path) > 1 and len(set(path)) == len(path) for path in routes), "bad reference")
    edges = edges_of(routes)
    require(doc["revision"] == sha256(encode(sorted(edges))).hexdigest(), "edge inventory")
    if home:
        _, labels, info = data(home)
        require(doc["source"] == info and len(labels) == len(rows), "speaker or query counts")
        for row, (ref, _) in zip(rows, labels):
            require(all(row[k] == ref[k] for k in ref), "wrong reference")
    starts = Counter(path[0] for path in routes)
    same = Counter((path[0], path[-1]) for path in routes)
    sets = defaultdict(list)
    per_scene = defaultdict(list)
    for i, row in enumerate(rows, 1):
        require(row["number"] == i and len(row["text"]) == 64, "query order")
        ref = row["ref"]
        multi = starts[ref[0]] > 1
        sets["all"].append(row)
        sets["many" if multi else "one"].append(row)
        if len(ref) == 2:
            sets["single_step"].append(row)
        elif multi:
            sets["primary"].append(row)
            per_scene[str(row["scene"])].append(row)
            if len(ref) >= 11:
                sets["primary_long"].append(row)
        if same[ref[0], ref[-1]] > 1:
            sets["shared_endpoints"].append(row)
        for arm in ARMS:
            reply = row[arm]
            path = reply["route"]
            require(path[0] == ref[0] and len(path) >= 2 and edges_of([path]) <= edges, "nonedge")
            if reply["checked"]:
                require(reply["sealed"] == reply["dispatched"] == len(path) - 1
                        and reply["state"] == "SUCCEEDED" and len(set(path)) == len(path)
                        and reply["queried"] == [task(i, arm) + "/leg/" + str(path[1])], "operation mismatch")
                if arm != "goal":
                    require(tuple(path) in routes, "not demonstrated")
        require(row["goal"]["route"][-1] == row["ordered"]["route"][-1], "unmatched goal")
    pairs = (("ordered", "blind"), ("ordered", "goal"), ("ordered", "full"), ("full", "blind"))
    return dict(source=doc["source"], digest=sha256(encode(doc)).hexdigest(),
                edges=len(edges), nodes=len(set().union(*routes)), starts=len(starts),
                candidates_by_start=dict(sorted(Counter(starts.values()).items())),
                strata={g: count(group) for g, group in sets.items()},
                primary_scenes={scene: count(group) for scene, group in per_scene.items()},
                primary_contrasts={a + "-" + b: compare(sets["primary"], a, b) for a, b in pairs})


def review(folder=EVIDENCE, home=None):
    raw = (folder / "routes.json.gz").read_bytes()
    expected = json.loads((folder / "route-summary.json").read_bytes())
    require(expected["archive_sha256"] == sha256(raw).hexdigest(), "archive changed")
    result = summarize(json.loads(gzip.decompress(raw)), home)
    require(json.loads(encode(result)) == expected["results"], "summary changed")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "review", "verify"))
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    require(json.loads(LOCK.read_bytes()) == signature(), "source mismatch")
    if args.mode == "review":
        result = review(args.output or EVIDENCE, args.input)
    else:
        if not args.input:
            parser.error("--input required")
        doc = run(args.input)
        result = summarize(doc)
        if args.mode == "verify":
            require(result == review(args.output or EVIDENCE, args.input), "rerun mismatch")
        else:
            if not args.output:
                parser.error("--output required")
            args.output.mkdir(exist_ok=True, parents=True)
            archive = gzip.compress(encode(doc), mtime=0)
            with (args.output / "routes.json.gz").open("xb") as f:
                f.write(archive)
            report = dict(archive_sha256=sha256(archive).hexdigest(), results=result)
            with (args.output / "route-summary.json").open("xb") as f:
                f.write(json.dumps(report, sort_keys=True, indent=2).encode() + b"\n")
    print(result["strata"]["primary"])
    print(result["primary_contrasts"])


if __name__ == "__main__":
    main()
