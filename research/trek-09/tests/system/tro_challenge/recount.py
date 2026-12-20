"""Standalone SDD-168 receipt recount. Run in the repository root; no strategy or audit calls."""
from __future__ import annotations
import argparse, csv, gzip, hashlib, heapq, json, sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from tests.system.tro_mission.world import truth  # shared public scene generator only

TASKS = {
    "nav_map_report": ("先到前台，再为甲区建图，最后汇报当前位置。", ["前台不变，改为乙区建图。"]),
    "search_return": ("找出本层所有标志，逐个确认后返回起点并汇报。", ["红色标志不用确认了。"]),
    "conditional_inspection": ("把这层的会议室都检查一遍。只在门口观察，有人或看不清就标记待复核。电量低先回桩充电，回来接着查。最后回到出发点，报告检查结果。", ["跳过东区","优先检查西区"]),
}
PLAN = "7916fb75b6ba6ad2c95bb1c1c02bf897fbc66739a046db1c5df8bf1c2f0daf36"
KEYS = ("success","moves","charges","stale_effects","duplicate_effects","missing_entities","unexpected_entities")


def expect(ok, field):
    if not ok:
        raise ValueError(field)


def sha(content):
    return hashlib.sha256(content).hexdigest()


def render(data):
    return json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def min_cost(graph, start):
    dist = {start:0}
    queue = [(0,start)]
    while queue:
        score, u = heapq.heappop(queue)
        if score != dist[u]:
            continue
        for v, cost in graph[u].items():
            if score + cost < dist.get(v,float("inf")):
                dist[v] = score + cost
                heapq.heappush(queue,(score+cost,v))
    return dist


def review(row, scene):
    name, task, mode = row["trial_id"], row["task_family"], row["intervention"]
    edit, restart = mode in ("edit", "both"), mode in ("interrupt","both")
    nav = task == "nav_map_report"
    rooms = task == "conditional_inspection"
    phrase, changes = TASKS[task]
    revisions = changes if edit else []
    expect(row["text"] == phrase and row["edits"] == revisions, "request or changes")
    expect(row["world_sha256"] == sha(render(scene)), "scene digest")
    expect(row["restart"] == ("after_effect" if restart else None), "interrupt")
    unresolved = restart and row["method"] == "cursor_only"
    expect(row["queries"] == ([name + "/1"] if restart and not unresolved else []), "query binding")
    expect(row["halt"] == ("operation_unattributed" if unresolved else ""), "halt")
    entries = {e["id"]:e for e in scene["entities"]}
    if nav:
        required = {"desk", "乙" if edit else "甲"}
    else:
        required = {ident for ident,e in entries.items() if not edit or e["group"] not in ("东区","red")}
    receipts = row["receipts"]
    obs = row["observations"]
    expect(0 < len(receipts) <= 180 and len(obs) == len(receipts)+int(not unresolved), "length")
    expect(receipts[0]["command"]["kind"] == "move", "restart window")
    expect(not unresolved or len(receipts) == 1, "unknown effect continued")
    start, energy = "0", 470
    pos = start
    seen, visited, events = set(), set(), set()
    graph = defaultdict(dict)
    items, names, conflicts = {}, [], []
    moves = charges = priority_opportunities = 0
    for i, snapshot in enumerate(obs):
        visited.add(pos)
        neighbors = scene["edges"][pos]
        visible = [e for e in scene["entities"] if e["node"] == pos or e["node"] in neighbors]
        expected = dict(site=scene["site"], capacity=3200, reserve=30, energy=energy,
                        frame=i, here=pos, edges=neighbors, entities=visible)
        expect(render(snapshot) == render(expected),"observation")
        seen.update(e["id"] for e in visible)
        for v,cost in neighbors.items():
            graph[pos][v] = cost
            graph[v][pos] = cost
        if i == len(receipts):
            break
        receipt = receipts[i]
        cmd = receipt["command"]
        entity, kind, dest = cmd["entity"], cmd["kind"], cmd["point"]
        op = f"{name}/{i+1}"
        revision = len(revisions) if i else 0
        envelope = dict(binding="station-1", frame=i, entity=entity, kind=kind, point=dest,
                        operation_id=op, revision=revision, origin=pos, site=scene["site"],
                        task_id=name,trace_id=name+"-trace")
        expect(render(cmd) == render(envelope), "operation")
        event = receipt["event_id"]
        expect(isinstance(event,str) and len(event)==64 and event not in events,"event")
        events.add(event)
        if kind == "move":
            expect(dest in neighbors and entity is None,"adjacency")
            weight = neighbors[dest]
            moves += weight
            energy -= weight
            pos = dest
            expect(energy >= min_cost(graph,start)[pos] + 30,"insufficient reserve")
        elif kind == "charge":
            expect(dest == pos == start and entity is None and receipt["contact"] is True
                   and receipt["current_a"] > 0, "charge")
            energy = 3200
            charges += 1
        else:
            expect(entity in seen and entries[entity]["node"] == pos == dest, "wrong object")
            if nav:
                if not names:
                    expect(kind == "arrive" and entity == "desk", "arrival")
                    value = "desk"
                else:
                    expect(kind == "map", "wrong map")
                    value = dict(area=entity, cells=scene["patches"][pos], revision=revision, site=scene["site"])
            elif rooms:
                expect(kind == "inspect","action")
                value = scene["outcomes"][entity]
                if edit and entity in required:
                    from_dock = min_cost(graph,start)
                    from_here = min_cost(graph,pos)
                    eligible = [e for e in sorted(seen.intersection(required)-set(names))
                                if from_here[entries[e]["node"]] + from_dock[entries[e]["node"]] + 30 <= energy]
                    west = [e for e in eligible if entries[e]["group"] == "西区"]
                    if west and set(eligible)-set(west):
                        priority_opportunities += 1
                        if entity not in west:
                            conflicts.append(dict(frame=i, inspected=entity, eligible_west=west, energy=energy))
            else:
                expect(kind == "search", "action")
                value = entity
            expect(render(value) == render(receipt["value"]), "outcome")
            items[entity] = dict(operation_id=op, event_id=event, kind=kind, value=value,
                                 review=bool(rooms and value != "clear"))
            names.append(entity)
        expect(receipt["frame"] == i+1 and receipt["energy"] == energy and receipt["position"] == pos
               and receipt["status"] == "applied" and receipt["stopped"] is True, "effect")
    if not unresolved:
        expected_report = dict(items=items, frame=len(receipts), revision=len(revisions), site=scene["site"],
                               coordinate_frame="station",position=pos)
        expect(render(row["report"]) == render(expected_report), "report")
    else:
        expect(row["report"] is None, "unconfirmed report")
    missing, extra = required - set(names), set(names) - required
    repeats = len(names) - len(set(names))
    expired = sum(e not in required for e in names)
    ok = (not unresolved and not missing and not extra and not repeats and (nav or pos == start))
    return dict(success=ok, moves=moves, charges=charges, stale_effects=expired, duplicate_effects=repeats,
                missing_entities=len(missing), unexpected_entities=len(extra),
                observations=len(obs), commands=len(receipts), priority_opportunities=priority_opportunities,
                priority_conflicts=len(conflicts), conflict_cases=conflicts,
                strict_priority=bool(ok and not conflicts), success_with_conflict=bool(ok and conflicts),
                pending=unresolved, report=bool(items), replayed_events=row["replayed_events"],
                message_bytes=row["message_bytes"],replan_count=row["replan_count"],queries=len(row["queries"]))


def check(directory, reference):
    generated = directory.name == "generated"
    plan = {}
    for row in reference:
        for n in range(48 if generated else 1):
            if generated and row["layout"] != "development-A":
                continue
            prefix = f"G{n:02d}-" if generated else ""
            plan[prefix + row["trial_id"]] = dict(pair_id=prefix+row["pair_id"], method=row["method"],
                task_family=row["task_family"],intervention=row["intervention"],
                split="generated" if generated else "development",
                layout=f"generated-{n:02d}" if generated else row["layout"])
    expected_n = 2304 if generated else 144
    expect(len(plan) == expected_n,"wrong plan")
    csv_file = directory / "results.csv"
    rows = list(csv.DictReader(csv_file.open(encoding="utf-8-sig")))
    expect(len(rows) == len(plan) and {r["trial_id"] for r in rows} == set(plan), "wrong case IDs")
    expect({p.name for p in directory.glob("*.json.gz")} == {name+".json.gz" for name in plan}, "files")
    groups, stats = defaultdict(list), defaultdict(Counter)
    details, errors, pairs = {}, {}, Counter()
    contrasts = defaultdict(Counter)
    scene_hashes = defaultdict(set)
    for c in rows:
        key, method, fam = c["trial_id"],c["method"],c["task_family"]
        try:
            expect(c["status"]=="observed" and c["feasible"]=="True" and c["log_ref"] == key+".json.gz", "logref")
            blob = gzip.decompress((directory / (key+".json.gz")).read_bytes())
            expect(sha(blob) == c["evidence_ref"], "source bytes")
            t = json.loads(blob)
            expect(t["trial_id"] == key and all(t[k] == c[k] == v for k,v in plan[key].items()),"plan mismatch")
            expect(t["text"]==c["order_text_ref"] and t["world_sha256"] == c["truth_ref"], "binding")
            expect(all(float(t[k]) == float(c[k]) for k in ("run_order","seed","duration_ms","cpu_ms",
                   "replan_count","replayed_events","snapshot_bytes","message_bytes","model_calls")), "cost")
            expect(t["duration_ms"] <= 1000*float(c["time_budget_s"]) and t["model_calls"]==0,"budget")
            scene = truth(t["layout"],t["seed"],fam)
            scene_hashes[(t["layout"],fam)].add(t["world_sha256"])
            counts = review(t,scene)
            details[key] = counts
            for k in KEYS:
                expect(str(counts[k])==c[k],"CSV "+k)
            expect(int(c["queries"]) == counts["queries"] and
                   c["outcome"]==("pass" if counts["success"] else "fail"), "outcome")
            expect(c["failure_reason"] == ("operation_unattributed" if counts["pending"] else
                   "stale" if counts["stale_effects"] else ""), "reason")
            for label in (method, fam+"/"+method, "all"):
                stats[label].update({k:int(v) for k,v in counts.items() if type(v) in (int,bool)})
                stats[label]["n"] += 1
            groups[c["pair_id"]].append(c)
        except (ValueError, IndexError, KeyError, TypeError) as exc:
            errors[key] = str(exc)
    for pair, panel in groups.items():
        if len(panel)!=4:
            continue
        expect(len({(r["truth_ref"],r["seed"],r["layout"],r["intervention"],r["task_family"]) for r in panel})==1
               and {r["run_order"] for r in panel}==set("1234"),"inconsistent pairing")
        by_method = {r["method"]: details[r["trial_id"]] for r in panel}
        for key in ("success","strict_priority"):
            pair_score = "".join(str(int(by_method[m][key])) for m in ("trek","history_replan"))
            pairs[key+"_"+pair_score] += 1
            for name in ("history_replan","queue_only","cursor_only"):
                v = "".join(str(int(by_method[m][key])) for m in ("trek",name))
                contrasts[name+"_"+key][v] += 1
    return dict(csv_hash=sha(csv_file.read_bytes()), expected=expected_n, checked=len(details), errors=errors,
                totals=stats,pairs=pairs, by_method=contrasts,scenes=len(scene_hashes),
                fields_with_multiple_truths=sum(len(v)>1 for v in scene_hashes.values()),rows=details)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    plan = Path("tests/system/tro_mission/plan.csv")
    expect(sha(plan.read_bytes())==PLAN, "Wiki07 original CSV does not match")
    reference = list(csv.DictReader(plan.open(encoding="utf-8-sig")))
    result = check(args.path, reference)
    result.update(plan=PLAN,script=sha(Path(__file__).read_bytes()))
    with args.output.open("x",encoding="utf8") as out:
        json.dump(result,out,ensure_ascii=False,sort_keys=True,indent=1)
    print(args.path, result["expected"],result["checked"],Counter(result["errors"].values()),result["pairs"])
    print(list(result["errors"].items())[:4])
    for method in ("trek","history_replan","queue_only","cursor_only"):
        print(method,dict(result["totals"].get(method,{})))
