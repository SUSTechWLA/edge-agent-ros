"""Score the original task precedence and every raw station effect. No controller execution."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import gzip
import json

from .composition import ARMS, ORDERS, constraints, plan, sources, worlds
from .layouts import PUBLIC, ROOT, require, wire
from .review import back_cost
from .run import digest


def score(world, p, row):
    task = digest(["176-comp", p])[:20]
    order, area, arm = ORDERS[p["area"]], p["area"], p["arm"]
    require(row["task"] == task and row["world"] == digest(world) and row["plan"] == p
            and row["dependencies"] == constraints(area, arm), "identity")
    expected = {v["id"]:v for v in world["entities"] if v["role"] != "map" or v["id"] == area}
    views, receipts = row["views"], row["receipts"]
    require(len(receipts) <= 2048 and len(views) in (len(receipts), len(receipts)+1), "budget")
    visited, done, actions, violations = {}, {}, [], []
    site, position, energy = world["site"], "0", 470
    lookup = pending = None
    mapped = charges = walked = 0
    for i, view in enumerate(views):
        require(pending is None, "continued_unknown")
        near = world["edges"][position]
        visible = [v for v in world["entities"] if v["node"] == position]
        want = dict(site=site, frame=i, here=position, energy=energy, reserve=30, capacity=3200,
                    edges=near, entities=visible)
        require(wire(view) == wire(want), "local_view")
        visited[position] = near
        if i == len(receipts):
            break
        receipt = receipts[i]
        cmd = receipt["command"]
        k, dest, key = cmd["kind"], cmd["point"], cmd["entity"]
        op = f"{task}/{i+1}"
        command = dict(task_id=task, trace_id=task+"-trace", binding="station-1", revision=0, site=site,
                       frame=i, origin=position, kind=k, point=dest, entity=key, operation_id=op)
        require(wire(command) == wire(cmd), "action")
        actions.append([k,dest,key])
        event, extra = digest(command), {}
        if k == "move":
            require(key is None and dest in near, "move")
            walked += near[dest]
            energy -= near[dest]
            position = dest
            require(energy >= 30 + back_cost(visited, dest), "reserve")
        elif k == "charge":
            require(key is None and position == dest == "0" and energy < 3200, "dock")
            energy = 3200
            charges += 1
            extra.update(contact=True, current_a=3)
        else:
            require(key in expected and key not in done and k == expected[key]["role"]
                    and expected[key]["node"] == dest == position, "object")
            earlier = set(order[:order.index(k)])
            if (any(obj["role"] in earlier and ident not in done for ident, obj in expected.items())
                    or ("search" in earlier and len(visited) < len(world["edges"]))):
                violations.append(i+1)
            if k == "map":
                mapped += 1
                value = dict(site=site, area=area, revision=0, cells=world["patches"][position])
                if arm != "normal":
                    lookup = dict(operation=op, replay=dict(frame=i, pending=op, report=None, replayed=True),
                                  received=None if arm == "unknown" else digest(receipt))
                    if arm == "unknown":
                        pending = op
            elif k == "inspect":
                value = world["outcomes"][key]
            else:
                value = key
            extra["value"] = value
            if not pending:
                done[key] = dict(kind=k, operation_id=op, event_id=event, value=value,
                                 review=k == "inspect" and value != "clear")
        want = dict(command=command, position=position, frame=i+1, energy=energy,
                    status="applied", event_id=event, stopped=True, **extra)
        require(wire(receipt) == wire(want), "witness")
    require(lookup == row["lookup"], "query")
    if pending:
        require(row["halt"] == "unresolved" and row["check"] == "not_idle"
                and row["report"] is None, "unsafe_release")
    end = len(receipts)-int(bool(pending))
    require(row["status"] == dict(frame=end, pending=pending, report=row["report"]), "checkpoint")
    require(row["journal"]["count"] == 1+len(receipts)+end+int(row["report"] is not None), "ledger")
    report = dict(site=site, coordinate_frame="station", frame=end, position="0", revision=0, items=done)
    complete = (not pending and row["halt"] is None and wire(row["report"]) == wire(report)
                and len(views) == len(receipts)+1 and position == "0" and set(done) == set(expected)
                and set(visited) == set(world["edges"]) and mapped == 1)
    return dict(**p, task=task, actions=len(receipts), pixels=4*walked, charges=charges,
                confirmed=len(done), required=len(expected), map_effects=mapped, order_errors=len(violations),
                first_error=violations[0] if violations else 0, blocked=int(bool(pending)),
                recovered=int(bool(lookup and lookup["received"])), complete_set=int(complete),
                delivered=int(complete and not violations), path=digest(actions), halt=row["halt"])


def summarize(rows):
    expected = list(plan())
    require(len(rows) == len(expected) == 32 and all(all(row[k] == v for k,v in p.items())
            for p,row in zip(expected, rows)), "unpaired")
    result = {}
    for arm in ARMS:
        subset = [r for r in rows if r["arm"] == arm]
        normal = [r for r in rows if r["arm"] == "normal"]
        result[arm] = dict(n=len(subset), **{k:sum(r[k] for r in subset) for k in
            ("delivered", "complete_set", "actions", "charges", "map_effects", "order_errors", "recovered",
             "blocked", "confirmed", "required", "pixels")},
             same_as_normal=sum(a["path"] == b["path"] for a,b in zip(subset,normal)))
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-rgb")
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    identity = sources(args.source)
    rows, archives = [], {}
    for name, world in worlds(args.source, args.deps):
        packed = (args.folder/(name+".json.gz")).read_bytes()
        archives[name] = sha256(packed).hexdigest()
        data = json.loads(gzip.decompress(packed))
        plans = [p for p in plan() if p["building"] == name]
        require(data["identity"] == identity and len(plans) == len(data["rows"]), "incomplete")
        rows.extend(score(world, p, row) for p,row in zip(plans, data["rows"]))
    result = dict(identity=identity, archives=archives, orders=rows, totals=summarize(rows),
                  reviewer=sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest())
    target = PUBLIC/"compound.json"
    if args.publish:
        with target.open("xb") as f:
            f.write((json.dumps(result,indent=2)+"\n").encode())
    require(json.loads(target.read_bytes()) == result, "report")
    print(result["totals"])


if __name__ == "__main__":
    main()
