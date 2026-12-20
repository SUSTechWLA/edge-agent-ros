"""SDD-174. Recreate each observation, decision, readback and effect before scoring."""
import argparse
import csv
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import StringIO
from pathlib import Path
from random import Random
from statistics import mean, median

from navigation.open_floor import live_policy as policy
from .world import ARMS, REGIMES, ORDER, World, check, digest, graph, wire


def trial(g, site, seed, regime, arm):
    task = f"{site}-{seed}-{regime}-{arm}"
    w = World(g, task, seed, regime)
    s = policy.start(task, "trace", "binding", w.site, ORDER, final_sweep=arm == "audit")
    events, lookup, halt, rejected = [], None, "", ""
    while True:
        view = w.view(s["cursor"])
        try:
            c = policy.issue(s, view, refresh="local" if arm == "audit" else arm)
        except ValueError as exc:
            halt = str(exc)
            break
        if c is None:
            break
        try:
            w.admit(c, "trace", "binding")
        except ValueError as exc:
            rejected = str(exc)
            break
        edit = w.edit()
        if edit:
            policy.revise(s, edit, s["revision"])
        receipt = w.apply()
        if c["kind"] == "charge" and not lookup:
            s = json.loads(wire(s))
            lookup = s["pending"]["operation_id"]
            receipt = json.loads(wire(w.effects[lookup]))
        policy.acknowledge(s, receipt)
        events.append([digest(view), c["kind"], c["point"], c["entity"], edit, digest(receipt)])
    report = s["report"]
    row = dict(site=site, seed=seed, regime=regime, arm=arm, halt=halt, rejected=rejected,
               lookup=lookup, sweeps=s["sweeps"], fallback=s["fallbacks"], **w.verdict(report))
    return dict(row=row, map_digest=digest(g), changes=w.updates, records=events,
                last_view=digest(view), report=report)


def panel(job):
    label, site, seed, g = job
    cells = ([(r, a) for r in ("silent", "mislocated") for a in ("local", "audit")] +
             [("late", "audit")] if label == "stress" else [(r, a) for r in REGIMES for a in ARMS])
    records = [trial(g, site, seed, r, arm) for r, arm in cells]
    targets = {tuple(i["node"] for i in r["changes"][:3]) for r in records if len(r["changes"]) >= 3}
    check(len(targets) <= 1, "unpaired_targets")
    return label, records


def contrast(rows, arm, field):
    subset = [x for x in rows if x["regime"] == "located"]
    by = {(x["seed"], x["arm"]): x[field] for x in subset}
    diff = [x[field] - by[x["seed"], arm] for x in subset if x["arm"] == "local"]
    rand = Random(174)
    boot = sorted(sum(rand.choices(diff, k=len(diff)))/len(diff) for _ in range(10000))
    return dict(mean=mean(diff), interval=[boot[249], boot[9749]], positive=sum(d > 0 for d in diff),
                negative=sum(d < 0 for d in diff), ties=diff.count(0))


def aggregate(rows):
    result = {}
    for cell in sorted({(r["regime"], r["arm"]) for r in rows}):
        group = [r for r in rows if (r["regime"], r["arm"]) == cell]
        data = {k: sum(x[k] for x in group) for k in
                ("delivered", "candidate", "missing", "extra", "unverified", "moves", "energy",
                 "charges", "inspected", "verified", "effects", "updates", "sweeps", "fallback", "edits")}
        data.update(n=len(group), halts=sum(bool(x["halt"]) for x in group),
                    rejected=sum(bool(x["rejected"]) for x in group),
                    recovered=sum(bool(x["lookup"]) for x in group))
        for k in ("effects", "charges", "verified", "required"):
            values = [x[k] for x in group]
            data[k+"_range"] = [min(values), median(values), max(values)]
        result["-".join(cell)] = data
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["run", "review"])
    ap.add_argument("graphs", type=Path)
    ap.add_argument("archive", type=Path)
    ap.add_argument("evidence", type=Path)
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    graphs = json.loads(args.graphs.read_bytes())
    check(sorted(graphs) == ["E5", "F5", "HIH", "KPT4A"], "map_list")
    plans = ([("generated", "gen", i, graph(i)) for i in range(174000, 174032)] +
             [("external", name, 174050+i, graphs[name]["edges"]) for i, name in enumerate(sorted(graphs))] +
             [("stress", "gen", i, graph(i)) for i in range(174100, 174116)])
    files = ["edge_contracts/live_mission.py", "navigation/open_floor/live_policy.py",
             "edge_contracts/trace_content.py", *["tests/system/tro_live/"+f
                                                for f in ("world.py", "study.py", "protocol.md")]]
    sources = {f: sha256(Path(f).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for f in files}
    stats = dict(sources=sources, maps=sha256(args.graphs.read_bytes()).hexdigest())
    rows, streams = {}, []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for label, records in pool.map(panel, plans):
            rows.setdefault(label, []).extend(r["row"] for r in records)
            streams.extend(wire(r)+b"\n" for r in records)
    raw = b"".join(streams)
    stats["sha256_uncompressed"] = sha256(raw).hexdigest()
    out = StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows["generated"][0]), lineterminator="\n")
    writer.writeheader()
    for k, data in rows.items():
        stats[k] = aggregate(data)
        writer.writerows(data)
    stats["local_minus"] = {a: {k: contrast(rows["generated"], a, k)
                               for k in ("delivered", "moves", "energy", "effects")} for a in ("global", "once")}
    artifacts = {"orders.csv": out.getvalue().encode(), "results.json":
                 (json.dumps(stats, ensure_ascii=False, sort_keys=True, indent=2)+"\n").encode()}
    if args.action == "run":
        args.archive.parent.mkdir(exist_ok=True, parents=True)
        args.evidence.mkdir(exist_ok=True, parents=True)
        with args.archive.open("xb") as f:
            f.write(gzip.compress(raw, compresslevel=5, mtime=0))
        for k, v in artifacts.items():
            (args.evidence/k).write_bytes(v)
    else:
        check(gzip.decompress(args.archive.read_bytes()) == raw, "trace_mismatch")
        for k, v in artifacts.items():
            check((args.evidence/k).read_bytes().replace(b"\r\n", b"\n") == v, "evidence_mismatch:"+k)
    print(stats["sha256_uncompressed"], len(streams), args.action)


if __name__ == "__main__":
    main()
