"""Post hoc checks for geometry reuse. These do not redefine the primary samples."""
import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path
from random import Random
from statistics import median

from .discovery import layout, FRESH_SEEDS, SEEDS
from .__main__ import encode


def summarize(folder):
    old, new = [{layout(k)[2] for k in seeds} for seeds in (SEEDS, FRESH_SEEDS)]
    out = dict(development_walls=len(old), confirmation_walls=len(new), shared_walls=len(old & new),
               distinct_configurations=len(set(layout(k) for k in (*SEEDS,*FRESH_SEEDS))))
    seen = set(old)
    unique = []
    for k in FRESH_SEEDS:
        walls = layout(k)[2]
        if walls not in seen:
            unique.append(k)
            seen.add(walls)
    out["unique_seeds"] = unique
    with gzip.open(folder/"confirmation/trials.jsonl.gz", "rb") as f:
        trials = {(r["seed"], r["arm"]): r for r in map(json.loads, f) if r["scene"] == "reopen"}
    out["dynamic"] = {}
    for method in ("trek", "nearest"):
        sample = {}
        for name, group in (("all", FRESH_SEEDS), ("unshared_unique", unique),
                            ("tree_stratum", FRESH_SEEDS[:32]), ("additional_doors_stratum", FRESH_SEEDS[32:])):
            before = [trials[k, method] for k in group]
            after = [trials[k, method+"_revisit"] for k in group]
            change = [int(y["status"]=="found")-int(x["status"]=="found") for x,y in zip(before,after)]
            sample[name] = dict(pairs=len(group), success=[sum(r["status"]=="found" for r in rows)
                                                         for rows in (before, after)],
                                moves=[sum(r["steps"]-r["waits"] for r in rows) for rows in (before, after)],
                                gained=change.count(1), lost=change.count(-1))
            if name == "all":
                clusters = defaultdict(list)
                for seed, effect in zip(group, change):
                    clusters[layout(seed)[2]].append(effect)
                rng = Random(167091)
                resampled = []
                for _ in range(10000):
                    # Keep every task on a resampled geometry together.
                    draw = rng.choices(list(clusters.values()), k=len(clusters))
                    resampled.append(sum(map(sum, draw))/sum(map(len, draw)))
                resampled.sort()
                sample[name]["wall_cluster_ci95"] = [resampled[249], resampled[9749]]
        out["dynamic"][method] = sample
    with gzip.open(folder/"pilot/main.jsonl.gz", "rb") as f:
        pilots = list(map(json.loads, f))
    clocks = {(r["plan"]["pair"], r["plan"]["method"]): r["elapsed_us"] for r in pilots}
    diffs = [clocks[k, "history_replan"] - v for (k, m), v in clocks.items() if m=="trek"]
    out["diagnostic_time"] = dict(history_minus_trek_us=median(diffs), history_slower=sum(x>0 for x in diffs),
        median_us={method:median(r["elapsed_us"] for r in pilots if r["plan"]["method"]==method)
                   for method in ("trek", "history_replan", "queue_only", "cursor_only")})
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    evidence = args.folder/"sensitivity.json"
    result = summarize(args.folder)
    if args.save:
        with evidence.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
    if encode(json.loads(evidence.read_bytes())) != encode(result):
        raise ValueError("sensitivity_changed")
    print(json.dumps(result))
