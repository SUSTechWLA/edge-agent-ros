"""SDD-174. Finite connected, reversible topologies and versioned local inventories."""
from copy import deepcopy
import heapq

from edge_contracts.live_mission import STATE_VERSION, name, require, parse, amendment
from edge_contracts.trace_content import encoded


def start(task, trace, binding, site, text, *, final_sweep=False):
    require(type(final_sweep) is bool, "bad_sweep")
    require(all(name(x) for x in (task, trace, binding, site)), "invalid_identity")
    return dict(task_id=task, trace_id=trace, binding=binding, site=site, version=STATE_VERSION,
                labels=parse(text), exclude=[], revision=0, cursor=0, frame=0, here="0",
                graph={}, inventory={}, unlocated=[], dirty=[], history={}, facts={}, events={}, pending=None,
                final_sweep=final_sweep, swept=None, sweeps=0, returning=False, report=None, fallbacks=0)


def revise(s, text, revision):
    require(type(revision) is int and s["revision"] == revision and s["report"] is None, "stale_edit")
    require(not s["pending"] or s["pending"]["kind"] in ("move", "charge"), "resolve_operation")
    key, value = amendment(text)
    require(value not in s[key] and len(s[key]) < 32, "invalid_edit")
    s[key].append(value)
    s["revision"] += 1


def _ingest(s, view, mode):
    here, g = s["here"], s["graph"]
    require(set(view) == {"site", "frame", "here", "energy", "capacity", "reserve", "edges",
                          "objects", "complete", "cursor", "changes"}, "view_fields")
    require(view["site"] == s["site"] and type(view["frame"]) is int and view["frame"] == s["frame"]
            and view["here"] == here and view["complete"] is True, "stale_or_incomplete")
    for k in ("energy", "capacity", "reserve"):
        require(type(view[k]) is int and view[k] == s.get(k, view[k]), "energy_changed")
    require(0 < view["reserve"] <= view["energy"] <= view["capacity"], "energy_range")
    end, changes = view["cursor"], view["changes"]
    require(type(end) is int and end >= s["cursor"] and type(changes) is list
            and len(changes) <= 512, "watermark")
    dirty = set(s["dirty"])
    unknown = set(s["unlocated"])
    if end != s["cursor"]:
        complete = len(changes) == end - s["cursor"]
        hints = set()
        for i, record in enumerate(changes, s["cursor"]+1):
            require(type(record) is dict and set(record) == {"seq", "node"}
                    and type(record["seq"]) is int and (record["node"] is None or name(record["node"])),
                    "invalid_change")
            complete &= record["seq"] == i and record["node"] is not None
            hints.add(record["node"])
        if not complete and mode != "once":
            s["fallbacks"] += 1
        if mode == "global" or (mode == "local" and not complete):
            dirty.update(g)
        elif mode == "local":
            dirty.update(hints.intersection(g))
            unknown.update(hints.difference(g))
    else:
        require(not changes, "uncommitted_change")
    edges = view["edges"]
    require(type(edges) is dict and len(edges) <= 511 and all(
        name(n) and n != here and type(d) is int and d > 0 and
        (n not in g or g[n].get(here) == d) for n, d in edges.items()), "edge_conflict")
    require(here not in g or g[here] == edges, "topology_changed")
    require(all(here not in adj or edges.get(node) == adj[here] for node, adj in g.items()), "missing_edge")
    require(len(set(g).union(*g.values(), edges, {here})) <= 512, "graph_budget")
    require(type(view["objects"]) is list and len(view["objects"]) <= 16, "inventory_budget")
    items = {}
    for item in view["objects"]:
        require(type(item) is dict and set(item) == {"id", "generation", "label", "zone"} and
                all(name(item[k]) for k in ("id", "label", "zone")) and
                type(item["generation"]) is int and item["generation"] >= 1, "bad_entity")
        key = item["id"]
        old = s["history"].get(key)
        require(key not in items, "duplicate_entity")
        if old:
            require(old["node"] == here and (item["generation"] > old["object"]["generation"] or
                    (item == old["object"] and key in s["inventory"][here])), "generation_conflict")
        items[key] = deepcopy(item)
        s["history"][key] = {"node": here, "object": deepcopy(item)}
    require(len(s["history"]) <= 8192, "entity_budget")
    dirty.discard(here)
    g[here] = dict(edges)
    # An unseen address can still be beyond a frontier. Once there are no
    # unexplored neighbours, a remaining address contradicts the feed.
    unknown.discard(here)
    if unknown and (len(unknown) > 512 or all(n in g for adj in g.values() for n in adj)):
        dirty.update(set(g) - {here})
        s["fallbacks"] += 1
        unknown.clear()
    s["unlocated"] = sorted(unknown)
    s["inventory"][here] = items
    s.update(cursor=end, dirty=sorted(dirty), **{k: view[k] for k in ("energy", "capacity", "reserve")})


def _distances(g, source):
    dist, todo = {}, [(0, source, source)]
    adj = {k: dict(v) for k, v in g.items()}
    for n, edges in g.items():
        for dst, cost in edges.items():
            adj.setdefault(dst, {})[n] = cost
    while todo:
        d, node, first = heapq.heappop(todo)
        if node in dist:
            continue
        dist[node] = (d, first)
        for target, cost in adj[node].items():
            if target not in dist:
                heapq.heappush(todo, (d + cost, target, target if node == source else first))
    return dist


def _action(s, item):
    if item["label"] not in s["labels"] or item["zone"] in s["exclude"]:
        return None
    fact = s["facts"].get(item["id"])
    if not fact or fact["generation"] != item["generation"]:
        return "inspect"
    if fact["inspect"]["value"] == "alert" and "verify" not in fact:
        return "verify"
    return None


def _report(s):
    current = {}
    for items in s["inventory"].values():
        for key, item in items.items():
            if item["label"] in s["labels"] and item["zone"] not in s["exclude"]:
                current[key] = deepcopy(s["facts"][key])
    return dict(status="candidate", site=s["site"], as_of=s["cursor"], revision=s["revision"],
                frame=s["frame"], nodes=len(s["graph"]), current=current, effect_count=len(s["events"]))


def issue(s, view, *, refresh="local"):
    """Only local is exposed by the provider. Global/once are matched study controls."""
    require(refresh in ("local", "global", "once") and not s["pending"] and not s["report"], "not_ready")
    # Atomic rejection even for consumers without a journal. Ingestion only
    # replaces per-site records. Never mutate nested records of the caller.
    working = dict(s, **{k: s[k].copy() for k in ("graph", "history", "inventory")})
    result = _issue(working, view, refresh)
    s.update(working)
    return result


def _issue(s, view, refresh):
    _ingest(s, view, refresh)
    here, g = s["here"], s["graph"]
    near, home = _distances(g, here), _distances(g, "0")
    require(s["energy"] >= home[here][0]+s["reserve"], "return_budget")
    jobs = {}
    for n, items in s["inventory"].items():
        for key, item in sorted(items.items()):
            kind = _action(s, item)
            if kind:
                jobs[n] = (kind, item)
                break
    work = set(near).difference(g).union(jobs, s["dirty"])
    if (not work and here == "0" and not s["returning"] and s["final_sweep"]
            and s["swept"] != s["revision"]):
        s["swept"] = s["revision"]
        s["sweeps"] += 1
        work.update(set(g) - {here})
        s["dirty"] = sorted(work)
    action, point, entity = "move", here, None
    if s["returning"]:
        point = near["0"][1]
        if here == "0":
            action = "charge"
    elif here in jobs:
        action, entity = jobs[here]
    elif work or here != "0":
        possible = [n for n in work if 2*home[n][0] + s["reserve"] <= s["capacity"]]
        require(not work or possible, "insufficient_capacity")
        goal = min(possible, key=lambda n: (near[n][0], n)) if possible else "0"
        point = near[goal][1]
        if s["energy"]-g[here][point] < home[point][0]+s["reserve"]:
            require(here != "0" or s["energy"] < s["capacity"], "insufficient_capacity")
            s["returning"] = True
            point = near["0"][1]
            if here == "0":
                action = "charge"
    else:
        s["report"] = _report(s)
        return None
    require(s["frame"] < 4096, "step_budget")
    command = {k: s[k] for k in ("site", "task_id", "trace_id", "binding", "frame", "revision", "cursor")}
    command.update(kind=action, origin=here, point=point, entity=deepcopy(entity),
                   operation_id=f'{s["task_id"]}/{s["frame"]+1}')
    s["pending"] = command
    return deepcopy(command)


def acknowledge(s, receipt):
    c = s["pending"]
    require(c and set(receipt) == {"command", "event_id", "stopped", "energy", "position", "value"}
            and encoded(receipt["command"]) == encoded(c) and receipt["stopped"] is True and
            receipt["position"] == c["point"] and name(receipt["event_id"])
            and receipt["event_id"] not in s["events"] and type(receipt["energy"]) is int, "wrong_effect")
    kind, value = c["kind"], receipt["value"]
    energy = s["energy"]
    if kind == "move":
        energy -= s["graph"][c["origin"]][c["point"]]
        require(value == "arrived", "arrival")
    elif kind == "charge":
        require(c["origin"] == "0" and type(value) is dict and value["contact"] is True
                and type(value["current"]) in (float, int) and 0 < value["current"] < float("inf"),
                "contact")
        energy = s["capacity"]
    elif kind == "inspect":
        require(value in ("clear", "alert"), "reading")
    else:
        require(kind == "verify" and value in ("confirmed", "dismissed"), "verification")
    require(receipt["energy"] == energy, "energy")
    if c["entity"]:
        item = c["entity"]
        if kind == "inspect":
            s["facts"][item["id"]] = dict(generation=item["generation"], node=s["here"])
        s["facts"][item["id"]][kind] = dict(value=value, event_id=receipt["event_id"],
                                             operation_id=c["operation_id"], revision=c["revision"])
    if kind == "charge":
        s["returning"] = False
    s["events"][receipt["event_id"]] = c["operation_id"]
    s.update(pending=None, energy=energy, here=c["point"], frame=s["frame"]+1)
