"""Independent replay of observations, receipts and order requirements for SDD-176."""
from argparse import ArgumentParser
import csv
import gzip
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from statistics import median

from tests.system.tro_mission.world import EDITS, SEARCH, TEXT, require, wire, digest
from .layouts import PUBLIC, BUILDINGS, STRIDE
from .run import LIMIT, METHODS, design, identity, overlay


def back_cost(visited, here):
    """Only use edges already revealed. Bellman-Ford independent of controller/path planner."""
    costs = {"0":0}
    for _ in range(len(visited)):
        changed = False
        for a, row in visited.items():
            for b, w in row.items():
                for x, y in ((a, b), (b, a)):
                    if x in costs and costs[x]+w < costs.get(y, 10**9):
                        costs[y] = costs[x]+w
                        changed = True
        if not changed:
            break
    return costs[here]


def score(graph, plan, row):
    world = overlay(graph, plan)
    family, method, task = plan["family"], plan["method"], digest(plan)[:20]
    active_kind, ignored = ("search", "red") if family == SEARCH else ("inspect", "东区")
    site = world["site"]
    require(plan == row["plan"] and row["task"] == task and row["text"] == TEXT[family]
            and row["world"] == digest(world), "binding")
    items = {e["id"]:e for e in world["entities"]}
    excluded = {k for k, e in items.items() if e["group"] == ignored}
    visited, done, prefix, over, path = {}, {}, set(), set(), []
    edited, queried = None, None
    position, energy = "0", 470
    moved = charges = length = reread = 0
    receipts = row["receipts"]
    require(len(receipts) <= LIMIT and len(row["inputs"]) in (len(receipts), len(receipts)+1), "budget")
    for i, view in enumerate(row["inputs"]):
        neighbours = world["edges"][position]
        visible = [e for e in items.values() if e["node"] == position]
        actual = dict(site=site, frame=i, here=position, energy=energy, edges=neighbours,
                      reserve=30, capacity=3200, entities=visible)
        require(wire(actual) == wire(view), "local_only")
        visited[position] = neighbours
        revision = int(edited is not None)
        if method == "history_replan":
            reread += 1 + 2*i + revision
        if i == len(receipts):
            break
        witness = receipts[i]
        command = witness["command"]
        kind, dest, key = (command[k] for k in ("kind", "point", "entity"))
        op = f"{task}/{i+1}"
        cmd = dict(task_id=task, trace_id=task+"-trace", binding="station-1", site=site,
                   operation_id=op, frame=i, origin=position, revision=revision,
                   kind=kind, point=dest, entity=key)
        require(wire(command) == wire(cmd), "action")
        event = digest(cmd)
        details = {}
        if kind == "move":
            require(key is None and dest in neighbours, "non_edge")
            cost = neighbours[dest]
            length += cost * STRIDE
            energy -= cost
            position = dest
            moved += 1
            require(energy >= 30 + back_cost(visited, dest), "reserve")
            if edited and not queried:
                if method == "history_replan":
                    # Restore replays through this intent, before its effect has been acknowledged.
                    reread += 1 + 2*i + revision + 1
                record = row["recovery"]
                require(record and type(record["snapshot_bytes"]) is int and record["snapshot_bytes"] > 0,
                        "snapshot")
                queried = dict(frame=i+1, query=op, result=digest(witness), snapshot_bytes=record["snapshot_bytes"])
        elif kind == "charge":
            require(key is None and dest == position == "0" and energy < 3200, "dock")
            details.update(contact=True, current_a=3)
            energy = 3200
            charges += 1
        else:
            require(kind == active_kind and key in items and items[key]["node"] == position == dest, "entity")
            require(key not in done, "duplicate")
            value = key if kind == "search" else world["outcomes"][key]
            details["value"] = value
            done[key] = dict(kind=kind, operation_id=op, event_id=event, value=value,
                             review=kind == "inspect" and value != "clear")
            if revision == 0:
                prefix.add(key)
            elif key in excluded:
                over.add(key)
            if plan["edit"] and len(done) == 5:
                edited = dict(frame=i+1, text=EDITS[family][0])
        expected = dict(command=cmd, position=position, energy=energy, frame=i+1, stopped=True,
                        status="applied", event_id=event, **details)
        require(wire(witness) == wire(expected), "effect")
        path.append([kind, dest, key])
    require(row["edit"] == edited and row["recovery"] == queried, "sequence")
    require(reread == row["reprocessed"], "work")
    wanted = set(items) if edited is None else set(items)-excluded | prefix
    missing = wanted - done.keys()
    report = dict(items=done, position=position, frame=len(receipts), revision=int(bool(edited)),
                  coordinate_frame="station", site=site)
    truthful = wire(row["report"]) == wire(report)
    accepted = bool(truthful and not row["halt"] and position == "0" and set(visited) == set(world["edges"])
                    and not missing and not over and bool(edited) == bool(queried) == plan["edit"]
                    and len(row["inputs"]) == len(receipts)+1)
    return dict(**plan, trial=task, delivered=int(accepted), truthful=int(truthful),
                stations=len(visited), actions=len(receipts), movements=moved, pixels=length,
                charges=charges, checked=len(done), required=len(wanted), missing=len(missing),
                extra=len(over), prefix_excluded=len(prefix & excluded) if edited else 0,
                edit_frame=edited["frame"] if edited else 0, recovery_frame=queried["frame"] if queried else 0,
                reprocessed=reread, halt=row["halt"] or "", action_hash=digest(path))


def summarize(rows):
    plans = list(design())
    require(len(rows) == len(plans) and all(all(r[k] == v for k,v in p.items()) for p,r in zip(plans, rows)),
            "incomplete")
    summary = {}
    for edit in (False, True):
        groups = {}
        for method in METHODS:
            seq = [r for r in rows if r["method"] == method and r["edit"] == edit]
            reference = [r for r in rows if r["method"] == "trek" and r["edit"] == edit]
            totals = {k:sum(r[k] for r in seq) for k in ("delivered", "truthful", "actions", "movements",
                      "pixels", "charges", "checked", "missing", "extra", "prefix_excluded", "reprocessed")}
            values = [r["actions"] for r in seq]
            groups[method] = dict(n=len(seq), **totals, min_actions=min(values), max_actions=max(values),
                                  median_actions=median(values), recovered=sum(r["recovery_frame"] > 0 for r in seq),
                                  same_as_trek=sum(a["action_hash"] == b["action_hash"] for a,b in zip(seq, reference)))
        summary["revised" if edit else "plain"] = groups
    return summary


def review(folder):
    expected = identity(folder)
    graphs = json.loads((folder/"graphs.json").read_bytes())
    rows, files = [], {}
    for name in BUILDINGS:
        raw = (folder/(name+".json.gz")).read_bytes()
        files[name] = sha256(raw).hexdigest()
        data = json.loads(gzip.decompress(raw))
        plans = [p for p in design() if p["building"] == name]
        require(expected == data["identity"] and len(data["rows"]) == len(plans), "source_or_count")
        rows.extend(score(graphs[name], p, r) for p,r in zip(plans, data["rows"]))
    result = dict(n=len(rows), identity=expected, reviewer=sha256(Path(__file__).read_bytes().replace(
                  b"\r\n", b"\n")).hexdigest(), archives=files,
                  layouts={b:graphs[b]["summary"] for b in BUILDINGS}, results=summarize(rows))
    csv_text = StringIO()
    writer = csv.DictWriter(csv_text, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return result, csv_text.getvalue()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    result, csv_table = review(args.folder)
    values = {"summary.json":json.dumps(result, indent=2)+"\n", "outcomes.csv":csv_table}
    for name, content in values.items():
        filename = PUBLIC/name
        if args.publish:
            with filename.open("xb") as f:
                f.write(content.encode("utf8"))
        require(filename.read_text(encoding="utf8") == content, "published_result")
    print(result["n"], result["results"])
