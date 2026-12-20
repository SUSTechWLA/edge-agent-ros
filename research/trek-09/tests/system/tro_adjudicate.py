"""SDD-168. Offline, fail-closed entry point for untrusted order records.

The caller supplies a plan cell from the evaluator's immutable design. Keep the
original matrix protocol and observation files unmodified for exact replay.
"""
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path
import random
from statistics import median, mean
import sys

from tests.system.tro_challenge.challenge import challenge
from tests.system.tro_mission.run import plan, scored, sources
from tests.system.tro_mission.world import truth, wire, require, TEXT, digest, audit


def adjudicate(row, cell):
    try:
        require(isinstance(row, dict) and all(wire(row[k]) == wire(v)
                for k,v in cell.items() if v != ""), "outside_design")
        world = truth(cell["layout"],cell["seed"],cell["task_family"])
        require(row["text"] == TEXT[cell["task_family"]] and row["world_sha256"] == digest(world),
                "order_or_site_changed")
        require(len(row["receipts"]) <= 180 and len(row["observations"]) <= 180, "step_budget")
        require(type(row["duration_ms"]) in (int,float) and 0 <= row["duration_ms"] <= 5000, "timeout")
        restarted = cell["intervention"] in ("interrupt", "both")
        edited = cell["intervention"] in ("edit", "both")
        require(row["restart"] == ("after_effect" if restarted else None), "incorrect_restart_window")
        if edited:
            require(type(row["accepted_ns"]) is int and type(row["commit_ns"]) is int
                    and 0 <= row["accepted_ns"] <= row["commit_ns"] <= row["duration_ms"]*1e6, "edit_clock")
        else:
            require("accepted_ns" not in row and "commit_ns" not in row, "unplanned_edit")
        require(isinstance(row["timing"],list) and len(row["timing"]) == len(row["observations"])
                and all(type(t) is int and t>=0 for t in row["timing"])
                and sum(row["timing"]) <= row["duration_ms"]*1e6, "invalid_clock")
        # The final sensor sample is used for the report, so validate it too.
        result = audit(row,world)
        if result["success"]:
            position = row["report"]["position"]
            last = row["receipts"][-1]
            edges = world["edges"][position]
            sample = dict(frame=last["frame"],site=world["site"],here=position,edges=edges,
                          energy=last["energy"],reserve=30,capacity=3200,
                          entities=[v for v in world["entities"] if v["node"] in (*edges,position)])
            require(wire(row["observations"][-1]) == wire(sample), "final_observation")
        return result
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError) as exc:
        return dict(success=False,failure_reason="invalid_record/"+type(exc).__name__)


def interval(values):
    rng = random.Random(168)
    estimates = sorted(sum(rng.choices(values,k=len(values)))/len(values) for _ in range(10000))
    return [mean(values),estimates[249],estimates[9749]]


def analysis(folder, split):
    control, faults = 0, Counter()
    pairs = defaultdict(dict)
    with (folder/"results.csv").open(encoding="utf-8",newline="") as f:
        table = {r["trial_id"]:r for r in csv.DictReader(f)}
    cells = list(plan(split))
    require(len(table)==len(cells) and json.loads((folder/"manifest.json").read_bytes())["sources"]==sources(),
            "source_or_count")
    for cell in cells:
        key = cell["trial_id"]
        row = json.loads(gzip.decompress((folder/(key+".json.gz")).read_bytes()))
        a = adjudicate(row,cell)
        require(a["success"]==scored(row)["success"] and str(a["success"])==table[key]["success"]
                and digest(row)==table[key]["evidence_ref"],"recount_mismatch")
        if split == "development" and cell["method"]=="trek":
            control += int(a["success"])
            for _,_,damaged in challenge(row):
                result = adjudicate(damaged,cell)
                faults["accepted" if result["success"] else "rejected"] += 1
        short = {k:row[k] for k in ("snapshot_bytes","message_bytes","duration_ms","replan_count")}
        short.update(success=int(a["success"]),us=sum(row["timing"])/1000,
                     trace=[[r["command"]["point"],r["command"]["entity"],r["command"]["kind"],
                             r["command"]["revision"],r["energy"]] for r in row["receipts"]])
        pairs[cell["pair_id"]][cell["method"]] = short
    layouts = defaultdict(list)
    for c in cells:
        if c["method"] == "trek":
            layouts[c["layout"]].append(pairs[c["pair_id"]])
    results = dict(n=len(cells),controls=control,faults=dict(faults),designs=len(layouts))
    for name in ("history_replan","queue_only","cursor_only"):
        results[name] = dict()
        for k in ("success","us","duration_ms","message_bytes","snapshot_bytes"):
            diffs = [mean(p["trek"][k] - p[name][k] for p in group) for group in layouts.values()]
            results[name][k] = interval(diffs) if split=="generated" else [mean(diffs)]
        results[name]["matched_actions"] = sum(p["trek"]["trace"]==p[name]["trace"] for p in pairs.values())
    results["median_decision_sum_us"] = {m:median(p[m]["us"] for p in pairs.values())
                                         for m in ("trek","history_replan")}
    results["median_duration_ms"] = {m:median(p[m]["duration_ms"] for p in pairs.values())
                                     for m in ("trek","history_replan")}
    return results


if __name__ == "__main__":
    base = Path(sys.argv[1])
    report = {s:analysis(base/s,s) for s in ("development","generated")}
    print(json.dumps(report,ensure_ascii=False,indent=2))
