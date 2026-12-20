"""SDD-169. Instrument the existing link and fallback paths on immutable inputs."""
import json
import math
import os
import random
import time
from collections import defaultdict
from statistics import median
from unittest.mock import patch

from navigation.landmark_route import link_segments
from navigation.route_experience import remember
from tests.system import sdd140_learning as replay
from .layout import (QUERIES, challenge, connected, design, free_space, layout, valid)


def require(ok, message):
    if not ok:
        raise ValueError("sdd169." + message)


def train(data):
    """Three permutations of the same observations, with serialized checkpoints."""
    ids = list(data["legs"])
    shuffled = ids[:]
    random.Random(data["seed"] + 2000000).shuffle(shuffled)
    snapshots, writes = {}, []
    for scheme, order in (("chronological", ids), ("recent", ids[4:]+ids[:4]), ("shuffled", shuffled)):
        book = []
        for n, op in enumerate(order, start=1):
            leg = data["legs"][op]
            start = time.perf_counter_ns()
            accepted = remember(book, data["epoch"], leg, op)
            elapsed = time.perf_counter_ns()-start
            snapshot = json.dumps(book)
            repeated = remember(book, data["epoch"], leg, op)
            require(accepted and not repeated and snapshot == json.dumps(book), "duplicate_write")
            require([r["operation_id"] for r in book] == order[max(0, n-32):n], "capacity")
            writes.append(dict(scheme=scheme, operation=op, elapsed_ns=elapsed,
                               accepted=accepted, repeated=repeated, unchanged=True))
            if scheme == "chronological":
                if n == 2:
                    snapshots["prior"] = snapshot
                if n == 4:
                    snapshots["updated"] = snapshot
                    snapshots["restored"] = json.dumps(json.loads(snapshots["prior"]))
                if n >= 32:
                    snapshots[f"p{n-4}"] = snapshot
        if scheme != "chronological":
            snapshots[scheme] = snapshot
    snapshots.update(fresh="[]", cache_only=snapshots["updated"], p32_no=snapshots["p32"])
    return snapshots, writes


def query(data, snapshots, key):
    name, condition, arm = key
    i, j = QUERIES[name]
    trail = data["trail"]
    grid = challenge(data, name, condition)
    epoch = data["epoch"] + ("/new" if condition == "epoch" else "")
    book = json.loads(snapshots[arm])
    damaged = None
    if condition == "corrupt":
        for record in book:
            if record["operation_id"] == f"leg-{i-1}":
                record["digest"] = "0"*64
                damaged = record["operation_id"]
    available = [r["operation_id"] for r in book]
    planner = replay.plan_route
    calls = 0

    def counted(request):
        nonlocal calls
        calls += 1
        return planner(request)

    with patch.object(replay, "plan_route", counted):
        start = time.perf_counter_ns()
        cached = None
        if arm != "fresh":
            cached = link_segments(book, epoch, trail[i], trail, i, j, replay.Check(grid))
        if cached:
            path, linked, reason = cached["path"], cached["linked_operations"], None
        elif arm in ("cache_only", "p32_no"):
            path, linked, reason = None, [], "no_admissible_experience"
        else:
            path, linked, reason = replay.proposal(grid, epoch, trail, [], i, j, False)
        elapsed = time.perf_counter_ns()-start
    return dict(query=name, condition=condition, arm=arm, epoch=epoch, damaged=damaged,
                available=available, path=path, linked=linked, reason=reason, calls=calls, elapsed_ns=elapsed)


def measure(data, snapshots, row, free, reachable):
    name, condition, arm = row["query"], row["condition"], row["arm"]
    i, j = QUERIES[name]
    a, b = data["trail"][i], data["trail"][j]
    path, linked = row["path"], row["linked"]
    require(type(row["calls"]) is int and row["calls"] == int(
        not linked and arm not in ("cache_only", "p32_no")), "calls")
    require(row["available"] == [r["operation_id"] for r in json.loads(snapshots[arm])], "book")
    require(row["epoch"] == data["epoch"] + ("/new" if condition == "epoch" else ""), "epoch")
    damage = f"leg-{i-1}"
    require(row["damaged"] == (damage if condition == "corrupt" and damage in row["available"] else None),
            "damage")
    require((path is None) == bool(row["reason"]) and isinstance(linked, list), "refusal")
    sources_ok = True
    if linked:
        required = [f"leg-{k}" for k in range(i-1, j-1, -1)]
        expected = [a] + [p for op in required for p in data["legs"][op][-2::-1]]
        sources_ok = (linked == required and all(op in row["available"] for op in required)
                      and row["epoch"] == data["epoch"] and row["damaged"] not in required
                      and path == expected and sum(map(math.dist, path, path[1:])) <= 1.28*math.dist(a, b))
    clear = valid(free, path, a, b)
    ok = reachable and clear and sources_ok
    return dict(reachable=reachable, valid=ok, hit=bool(linked) and ok,
                invalid_reuse=bool(linked) and not ok, invalid_output=path is not None and not ok,
                refused=path is None, missed=reachable and not ok,
                correct_denial=not reachable and path is None and not linked,
                length_m=round(math.fsum(map(math.dist, path, path[1:])), 6) if ok else None)


def run_layout(seed):
    require(replay.RADIUS == .90, "radius_changed")
    data = layout(seed)
    free = free_space(data["grid"])
    for op, path in data["legs"].items():
        require(valid(free, path, path[0], path[-1]) and path[0][0] < path[-1][0], "training:" + op)
    snapshots, writes = train(data)
    rows, probes = [], {}
    with patch.dict(os.environ, {"EDGE_DISABLE_NATIVE_GRID": "1", "EDGE_SURVEY_PATH_SMOOTHING": "constrained_v1"}):
        for key in design(seed):
            name, condition, _ = key
            if key[:2] not in probes:
                i, j = QUERIES[name]
                free = free_space(challenge(data, name, condition))
                feasible = connected(free, data["trail"][i], data["trail"][j])
                require(feasible == (condition not in ("closed", "unknown")), "challenge")
                probes[key[:2]] = free, feasible
            row = query(data, snapshots, key)
            row.update(measure(data, snapshots, row, *probes[key[:2]]))
            rows.append(row)
    return dict(data=data, writes=writes, rows=rows)


def compare(actual, reference):
    """Compare all nontiming fields against a deterministic replay."""
    require(actual.keys() == reference.keys() and actual["data"] == reference["data"], "inputs")
    for group in ("writes", "rows"):
        require(len(actual[group]) == len(reference[group]), "coverage")
        for a, b in zip(actual[group], reference[group]):
            require(type(a["elapsed_ns"]) is int and a["elapsed_ns"] > 0, "duration")
            expected = dict(b, elapsed_ns=a["elapsed_ns"])
            require(json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True),
                    "replay_" + group)


def summarize(records):
    groups, paired, costs = defaultdict(list), [], []
    for item in records:
        costs.append(sum(w["elapsed_ns"] for w in item["writes"][2:4]))
        table = {}
        for r in item["rows"]:
            q, c, arm = r["query"], r["condition"], r["arm"]
            groups[c, arm].append(r)
            table[q, c, arm] = r
        for q in QUERIES:
            prior, updated, restored, fresh = [table[q, "open", arm] for arm in
                                               ("prior", "updated", "restored", "fresh")]
            require(all(prior[k] == restored[k] for k in prior if k not in ("arm", "elapsed_ns")), "restore")
            paired.append(dict(query=q,
                               new_valid=not prior["valid"] and updated["valid"],
                               lost_valid=prior["valid"] and not updated["valid"],
                               retained_valid=prior["valid"] and updated["valid"],
                               new_hit=not prior["hit"] and updated["hit"],
                               lost_hit=prior["hit"] and not updated["hit"],
                               fewer_calls=updated["calls"] < prior["calls"],
                               faster_incl_write=updated["elapsed_ns"]+costs[-1] < prior["elapsed_ns"],
                               both=fresh["valid"] and updated["valid"],
                               fresh_m=fresh["length_m"], updated_m=updated["length_m"]))
    report = dict(layouts=len(records), cells=sum(map(len, groups.values())),
                  median_add_two_us=round(median(costs)/1000, 3), conditions={}, paired={})
    for (c, arm), rows in sorted(groups.items()):
        totals = {k: sum(r[k] for r in rows) for k in (
            "reachable", "valid", "calls", "hit", "invalid_reuse", "invalid_output",
            "refused", "missed", "correct_denial")}
        for q in QUERIES:
            subset = [r for r in rows if r["query"] == q]
            totals[q] = dict(hits=sum(r["hit"] for r in subset), valid=sum(r["valid"] for r in subset))
        report["conditions"].setdefault(c, {})[arm] = dict(
            n=len(rows), median_ms=round(median(r["elapsed_ns"] for r in rows)/1e6, 4), **totals)
    for q in QUERIES:
        subset = [r for r in paired if r["query"] == q]
        report["paired"][q] = dict(
            n=len(subset), **{k: sum(r[k] for r in subset) for k in
            ("new_valid", "lost_valid", "retained_valid", "new_hit", "lost_hit", "fewer_calls",
             "faster_incl_write", "both")},
            **{k: round(sum(r[k] for r in subset if r["both"]), 6) for k in ("fresh_m", "updated_m")})
    return report
