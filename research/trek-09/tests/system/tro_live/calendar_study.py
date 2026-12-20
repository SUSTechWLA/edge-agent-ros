"""Post-hoc generalization study. Targets and action times fixed before starting each policy."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from navigation.open_floor import live_policy as policy
from .world import LABELS, ORDER, World, check, digest, graph, wire
from .study import aggregate, contrast

MODES = ("local", "global", "once", "audit", "gap", "batch")


def schedule(g, seed):
    rng = Random(19*seed)
    return {len(g)*i//5: (n, rng.choice(LABELS), rng.choice(("西区","东区","北区")))
            for i, n in enumerate(rng.sample(sorted(set(g)-{"0"}), 5), 1)}


def run(g, seed, timetable, arm):
    # Suppress the earlier coverage-based mutations. Only the fixed calendar runs.
    w = World(g, f"calendar-{seed}-{arm}", seed, "static")
    s = policy.start(w.task, "t", "b", w.site, ORDER, final_sweep=arm == "audit")
    mode = dict(audit="once", gap="local", batch="local").get(arm, arm)
    records, hits, restart, error, reject = [], [], "", "", ""
    while True:
        view = w.view(s["cursor"])
        if arm == "gap" and view["cursor"] == 3:
            view["changes"] = []
        try:
            c = policy.issue(s, view, refresh=mode)
        except ValueError as exc:
            error = str(exc)
            break
        if not c:
            break
        try:
            w.admit(c, "t", "b")
        except ValueError as exc:
            reject = str(exc)
            break
        edit = w.edit()
        if edit:
            policy.revise(s, edit, s["revision"])
        receipt = w.apply()
        if c["kind"] == "charge" and not restart:
            s = json.loads(wire(s))
            restart = s["pending"]["operation_id"]
            receipt = deepcopy(w.effects[restart])
        policy.acknowledge(s, receipt)
        frame = len(w.effects)
        if frame in timetable:
            n, label, zone = timetable[frame]
            hits.append(int(n in w.visits and n != w.here))
            w.add(n, "a"+n, 2, label, zone)
            if arm != "batch":
                w.signals.append(dict(seq=len(hits), node=n))
            elif len(hits) == 5:
                w.signals.append(dict(seq=1, node=None))
        records.append([digest(view), c["kind"], c["point"], edit, digest(receipt)])
    score = w.verdict(s["report"])
    score["updates"] = len(hits)
    score["delivered"] &= int(len(hits) == 5 and bool(restart))
    row = dict(site="calendar", seed=seed, regime="located", arm=arm, halt=error, rejected=reject,
               lookup=restart, sweeps=s["sweeps"], fallback=s["fallbacks"], **score)
    return dict(row=row, observed_before_change=hits, records=records, last=digest(view), report=s["report"])


def panel(seed):
    g = graph(seed)
    plan = schedule(g, seed)
    return dict(seed=seed, graph=digest(g), schedule=list(plan.items()),
                traces=[run(g, seed, plan, arm) for arm in MODES])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("run", "review"))
    ap.add_argument("archive", type=Path)
    ap.add_argument("stats", type=Path)
    opt = ap.parse_args()
    with ProcessPoolExecutor(max_workers=3) as pool:
        result = list(pool.map(panel, range(174200, 174264)))
    raw = b"".join(wire(x)+b"\n" for x in result)
    data = [r for x in result for r in x["traces"]]
    rows = [r["row"] for r in data]
    check(len(rows) == 64*len(MODES), "missing_cell")
    stats = dict(results=aggregate(rows),
                 previously_visited={m:sum(sum(r["observed_before_change"]) for r in data
                                           if r["row"]["arm"] == m) for m in MODES},
                 local_minus={m:{k:contrast(rows, m, k) for k in ("delivered","moves","energy")}
                              for m in MODES[1:]},
                 source=sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                 digest=sha256(raw).hexdigest())
    encoded = (json.dumps(stats, sort_keys=True, indent=2)+"\n").encode()
    if opt.mode == "run":
        with opt.archive.open("xb") as f:
            f.write(gzip.compress(raw, compresslevel=4, mtime=0))
        opt.stats.write_bytes(encoded)
    else:
        check(raw == gzip.decompress(opt.archive.read_bytes()), "trajectory")
        check(encoded == opt.stats.read_bytes().replace(b"\r\n", b"\n"), "summary")
    print(len(rows), stats["digest"])


if __name__ == "__main__":
    main()
