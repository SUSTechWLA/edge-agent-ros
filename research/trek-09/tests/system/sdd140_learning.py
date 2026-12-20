"""SDD-140 AC-3. Counterfactual planning on one immutable, Edge-only archive.

Only the survey's measured stops are used. Each unordered, non-adjacent
pair is tested in the return direction supported by link_segments.
No live-observation flag, message, robot command or persisted book is written.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import time
from unittest.mock import patch

from edge_contracts.occupancy import Grid, clearance_mask
from exploration.survey_grid import RADIUS, SurveyGrid
from exploration.survey_route import plan_route
from navigation.grid_corridor import segment_admitted
from navigation.landmark_route import link_segments
from navigation.route_experience import length, remember


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path):
    with path.open(encoding="utf8") as file:
        for line in file:
            yield json.loads(line)


def load(edge):
    """Reconstruct single-attempt eligibility, never assume a cache survived."""
    memory = json.loads((edge/"local-memory.json").read_bytes())
    grid = SurveyGrid(edge)  # verifies the persisted grid checksum and geometry
    epoch = memory["epoch"]
    require(grid.cells and grid.epoch == epoch and epoch, "map epoch mismatch")
    final_scan = [s for s in rows(edge/"fusion/scan.jsonl") if s["stamp_ns"] == grid.scan_ns]
    require(len(final_scan) == 1 and len(final_scan[0]["ranges"]) == 360
            and all(r is not None and .05 <= r <= 20 for r in final_scan[0]["ranges"]), "missing map scan")
    log = defaultdict(list)
    for e in rows(edge/"tools.jsonl"):
        log[e.get("op"),e["kind"]].append(e)
    for e in rows(edge/"survey.jsonl"):
        log[e["operation_id"],e["kind"]].append(e)
    book, trail, excluded = [], [], {}
    last_scan = 0
    for op, step in memory["operations"].items():
        tool = step["tool"]
        if tool not in ("survey_origin", "survey_frontier"):
            continue
        result = step.get("result", {})
        if result.get("state") != "SUCCEEDED":
            excluded[op] = result.get("state", "unfinished")
            continue
        terminal = log[op,"terminal"]
        require(step["op"] == op == result["operation_id"] and len(terminal) == 1
                and terminal[0]["tool"] == tool and all(terminal[0][k] == v for k,v in result.items())
                and step["trace"]["trace_id"] == memory["survey"], "unconfirmed terminal")
        ev = result["evidence"]
        actual = [ev["x"], ev["y"]]
        require(ev["epoch"] == epoch and last_scan < ev["scan_ns"] <= grid.scan_ns
                and abs(ev["v"]) <= .02 and abs(ev["w"]) <= .04, "unconfirmed stop")
        last_scan = ev["scan_ns"]
        if tool == "survey_origin":
            require(not trail and actual == memory["origin"], "origin mismatch")
        else:
            attempts = step["attempts"]
            core = ev["core"]
            arrived = log[op,"arrive"]
            require(trail and attempts and len(arrived) == 1 and arrived[0]["actual"] == actual
                    and arrived[0]["core_id"] == attempts[-1]["key"] and arrived[0]["goal"] == step["goal"]
                    and arrived[0]["map"]["epoch"] == epoch and arrived[0]["map"]["scan_ns"] == last_scan
                    and attempts[-1]["terminal"] == core and not attempts[-1].get("cancel")
                    and core["found"] and core["state"] == "SUCCEEDED" and core["verified_count"] == 1
                    and len(core["points"]) == 1 and math.dist(core["points"][0], step["goal"]) <= .12
                    and math.dist(actual,step["goal"]) <= .12 and ev["stamp_ns"] > attempts[-1]["issued_ns"],
                    "unconfirmed arrival")
            if len(attempts) == 1:
                path = step["path"]
                require(step["pose"]["epoch"] == epoch and attempts[0]["key"] == op
                        and math.dist(trail[-1], path[0]) <= .18 and path[-1] == step["goal"]
                        and all(len(log[op,k]) == 1 for k in ("plan","dispatch","admission"))
                        and log[op,"plan"][0]["path"] == path == log[op,"dispatch"][0]["path"]
                        and log[op,"admission"][0]["accepted"] and log[op,"admission"][0]["key"] == op
                        and log[op,"dispatch"][0]["key"] == op, "unconfirmed leg")
                require(remember(book, epoch, path, op), "duplicate operation")
            else:
                excluded[op] = "multiple_attempts"
        trail.append(actual)
    # Navigation visits are appended to trail after the measured survey.
    require(trail and trail == memory["trail"][:len(trail)] and trail == memory.get("measured", trail)
            and len(trail) <= 15, "invalid trail")
    sources = {p:digest(edge/p) for p in ("local-memory.json","survey-grid.json","tools.jsonl",
                                         "survey.jsonl","fusion/scan.jsonl")}
    meta = dict(hashes=sources, revision=grid.revision, stations=len(trail), excluded=excluded,
                persisted_records=len(memory["experience"]), reconstructed=[e["operation_id"] for e in book],
                still_in_book=[e["operation_id"] for e in book if e in memory["experience"]])
    return grid.raw(), epoch, trail, book, meta


class Check:
    """An independent lazy mask per timed arm, using the same closed-cell admission."""
    def __init__(self, raw):
        self.raw = raw
        self.grid = None

    def __call__(self, path):
        if self.grid is None:
            self.grid = Grid(self.raw)
            self.safe = clearance_mask(self.grid, RADIUS)[0]
        return 2 <= len(path) <= 256 and all(segment_admitted(a,b,self.grid,self.safe.__getitem__)
                                              for a,b in zip(path,path[1:]))


def proposal(raw, epoch, trail, book, i, j, enabled):
    check = Check(raw)
    start, goal = trail[i], trail[j]
    if enabled:
        cached = link_segments(book[:], epoch, start, trail, i, j, check)
        if cached:
            return cached["path"], cached["linked_operations"], None
    x,y = raw["origin"][:2]
    res = raw["resolution"]
    fresh = plan_route(dict(published_grid=raw, live_grid=raw, pose=start, goal=goal,
                            bounds=[x,y,x+res*raw["width"],y+res*raw["height"]],
                            footprint_radius=RADIUS, max_step=.65, clearance_margin_m=.12,
                            execution_mode="continuous_path"))
    if fresh["state"] != "WAYPOINT":
        return None, [], fresh["reason"]
    path = fresh["through_points"]
    return (path, [], None) if check(path) else (None, [], "route outside observed clearance")


def invalidation(raw, epoch, trail, book, i, j, path):
    """A fresh epoch cannot use the old book. A synthetic wall cuts the verified leg."""
    stale = book[:]
    require(link_segments(stale, epoch+"/new", trail[i], trail, i, j, Check(raw)) is None and not stale,
            "cross-epoch route admitted")
    grid = Grid(raw)
    first, last = (grid.index(p) for p in (path[0], path[-1]))
    ax, ay = first%grid.width, first//grid.width
    bx, by = last%grid.width, last//grid.width
    cells = list(raw["cells"])
    if abs(bx-ax) >= abs(by-ay):
        indices = range((ax+bx)//2, len(cells), grid.width)
    else:
        offset = grid.width*((ay+by)//2)
        indices = range(offset,offset+grid.width)
    changed = 0
    for k in indices:
        if cells[k] == 0:
            cells[k] = 100
            changed += 1
    blocked = dict(raw,cells=cells)
    require(changed and not Check(blocked)(path), "ineffective synthetic obstruction")
    new_path, sources, reason = proposal(blocked, epoch, trail, book, i, j, True)
    require(not sources and new_path is None and reason, "replayed across closure")
    return dict(epoch_refused=True, wall_refused=True, new_obstacles=changed, fallback_refusal=reason)


def comparison(raw, epoch, trail, book, i, j, repeats, reverse):
    measured = {"fresh":[], "enabled":[]}
    results = {}
    for turn in range(repeats):
        for enabled in ((True,False) if (turn+reverse)%2 else (False,True)):
            tag = "enabled" if enabled else "fresh"
            begin = time.perf_counter_ns()
            result = proposal(raw, epoch, trail, book, i, j, enabled)
            measured[tag].append(time.perf_counter_ns()-begin)
            require(results.setdefault(tag, result) == result, "non-deterministic planning")
    scores = {}
    # Verification is outside the timed interval, identical in both arms.
    verifier = Check(raw)
    for tag, (path, sources, reason) in results.items():
        if path:
            require(path[0] == trail[i] and path[-1] == trail[j] and verifier(path), "unverified path")
        scores[tag] = dict(length_m=round(length(path),6) if path else None, refusal=reason,
                           times_ns=measured[tag], median_ms=round(median(measured[tag])/1e6,6))
    path, sources, _ = results["enabled"]
    if sources:
        scores["controls"] = invalidation(raw,epoch,trail,book,i,j,path)
    else:
        require(results["enabled"] == results["fresh"], "fallback changed result")
    return dict(first=i, last=j, distance_m=round(math.dist(trail[i], trail[j]),6),
                first_arm="enabled" if reverse else "fresh", linked=sources, fallback=not sources, **scores)


def summarize(rows):
    total = len(rows)
    hits = [r for r in rows if r["linked"]]
    both = [r for r in rows if not r["enabled"]["refusal"] and not r["fresh"]["refusal"]]
    result = dict(pairs=total, hits=len(hits), fallback=total-len(hits), paired_paths=len(both),
                  epoch_refused=sum(r["controls"]["epoch_refused"] for r in hits),
                  wall_refused=sum(r["controls"]["wall_refused"] for r in hits))
    for tag in ("enabled","fresh"):
        times = [r[tag]["median_ms"] for r in rows]
        result[tag] = dict(refusals=sum(bool(r[tag]["refusal"]) for r in rows),
                           median_ms=round(median(times),6) if times else None, sum_medians_ms=round(sum(times),6),
                           paired_length_m=round(sum(r[tag]["length_m"] for r in both),6))
    if rows:
        result["faster"] = sum(r["enabled"]["median_ms"] < r["fresh"]["median_ms"] for r in rows)
        result["net_saved_ms"] = round(result["fresh"]["sum_medians_ms"]-result["enabled"]["sum_medians_ms"],6)
    return result


def evaluate(raw, epoch, trail, book, repeats=2):
    require(2 <= repeats <= 8 and repeats%2 == 0, "use 2, 4, 6 or 8 alternating repetitions")
    rows, same, cluster, labels = [], [], [], []
    for point in trail:
        if not any(math.dist(point,p) <= .18 for p in cluster):
            cluster.append(point)
        labels.append(next(i for i,p in enumerate(cluster) if math.dist(p,point) <= .18))
    with patch.dict(os.environ, {"EDGE_SURVEY_PATH_SMOOTHING":"constrained_v1"}):
        for i in range(2,len(trail)):
            for j in range(i-1):
                if math.dist(trail[i],trail[j]) <= .18:
                    same.append([i,j])
                    continue
                if not rows:
                    for enabled in (False,True):
                        proposal(raw,epoch,trail,book,i,j,enabled)
                rows.append(comparison(raw,epoch,trail,book,i,j,repeats,len(rows)%2))
    distinct = {}
    for r in rows:
        key = tuple(sorted((labels[r["first"]],labels[r["last"]])))
        if key[0] != key[1]:
            distinct.setdefault(key,r)
    return dict(evaluable=bool(rows), repetitions=repeats, radius_m=RADIUS,
                nonadjacent_count=len(rows)+len(same), coincident=same, cluster_radius_m=.18, clusters=labels,
                all_pairs=summarize(rows), distinct_first=summarize(list(distinct.values())),
                hit_only=summarize([r for r in rows if r["linked"]]),
                fallback_only=summarize([r for r in rows if not r["linked"]]), rows=rows)


def run(root, repeats=2):
    edge = root if root.name == "edge" else root/"edge"
    raw,epoch,trail,book,meta = load(edge)
    result = evaluate(raw,epoch,trail,book,repeats)
    code = Path(__file__).resolve().parents[2]
    recipes = ("tests/system/sdd140_learning.py","navigation/landmark_route.py","navigation/route_experience.py",
               "exploration/survey_grid.py","exploration/survey_route.py","navigation/grid_corridor.py",
               "edge_contracts/occupancy.py")
    return dict(schema="sdd140.offline_learning.v1", run=edge.parent.name, evidence=meta,
                implementation={p:digest(code/p) for p in recipes},
                scope="Reconstructed single-attempt survey legs on the last saved grid. No execution claims.",
                platform=platform.system(), python=platform.python_version(), **result)


def idle():
    if os.name != "nt":
        return None
    import ctypes as ct
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    handle = ct.c_void_p(-1)
    cpu, system = ct.c_size_t(),ct.c_size_t()
    if not kernel.GetProcessAffinityMask(handle,ct.byref(cpu),ct.byref(system)):
        raise ct.WinError(ct.get_last_error())
    one = cpu.value & -cpu.value
    if not kernel.SetPriorityClass(handle,0x40) or not kernel.SetProcessAffinityMask(handle,ct.c_size_t(one)):
        raise ct.WinError(ct.get_last_error())
    return dict(priority="idle", logical_cpu=one.bit_length()-1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--repeats",type=int,default=2)
    args = parser.parse_args()
    affinity = idle()
    edge = args.root if args.root.name == "edge" else args.root/"edge"
    require(not args.out.resolve().is_relative_to(edge.resolve()), "read-only evidence")
    report = run(args.root,args.repeats)
    report["process"] = affinity
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf8")
    print(json.dumps(report["all_pairs"]))
