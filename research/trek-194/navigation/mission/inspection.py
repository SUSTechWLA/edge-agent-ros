"""Adaptive consumer of SDD-174. Never poll a vehicle or accept its own report."""
from copy import deepcopy
from typing import Protocol

from edge_contracts.live_mission import require, name
from edge_contracts.mission_order import VERSION, digest
from navigation.open_floor import live_policy as base


class InspectionSite(Protocol):
    """Local signed-off station. The authority for admission, effects and external audit."""
    site: str

    def observe(self, cursor: int, viewpoint: int) -> dict: ...
    def execute(self, intent: dict) -> dict: ...
    def query(self, operation_id: str) -> dict | None: ...
    def verify(self, report: dict) -> bool: ...
    def edit(self, revision: int) -> str | None: ...


def begin(task, trace, binding, site, text, *, adaptive=False):
    s = base.start(task, trace, binding, site, text, final_sweep=True)
    s.update(consumer=VERSION, corrections=0, relocations=0, closures=0, views=0,
             adaptive=adaptive, extended=False)
    return s


def observe(site, cursor):
    """A failed view never means an empty station. Repositioning is local sensing only."""
    first = None
    for offset in (0, 1, -1):
        sample = site.observe(cursor, offset)
        stamp = tuple(sample[k] for k in ("site", "frame", "here", "cursor"))
        if first is None:
            first = stamp
        require(first == stamp, "view_changed_during_rescan")
        if sample.get("complete") is True:
            return sample, {0: 1, 1: 2, -1: 3}[offset]
    raise ValueError("observation_unresolved")


def connected(graph, here):
    adjacent = {k: set(v) for k, v in graph.items()}
    for node, neighbors in graph.items():
        for n in neighbors:
            adjacent.setdefault(n, set()).add(node)
    found, todo = {here}, [here]
    while todo:
        for n in adjacent[todo.pop()] - found:
            found.add(n)
            todo.append(n)
    return found


def advance(s, view, views=1):
    """Apply a trusted same-station observation atomically, including topology corrections."""
    require(not s["pending"] and s["report"] is None and s["consumer"] == VERSION, "not_ready")
    here = s["here"]
    require(view["site"] == s["site"] and view["here"] == here and view["frame"] == s["frame"]
            and view["complete"] is True, "stale_or_incomplete")
    # Copy only the maps that might be changed, including the two ends of a changed edge.
    w = dict(s, graph=s["graph"].copy(), history=s["history"].copy(), inventory=s["inventory"].copy())
    w["views"] += views
    if "energy" in w and view["energy"] != w["energy"]:
        require(type(view["energy"]) is int and view["reserve"] <= view["energy"] < w["energy"],
                "unexplained_energy")
        w["energy"] = view["energy"]
        w["corrections"] += 1

    graph = w["graph"]
    edges = view["edges"]
    require(type(edges) is dict and len(edges) <= 511 and all(
        name(n) and n != here and type(cost) is int and cost > 0 for n, cost in edges.items()), "bad_edges")
    old = graph.get(here, {n: a[here] for n, a in graph.items() if here in a})
    if old != edges:
        for n in old.keys() | edges.keys():
            if n in graph:
                graph[n] = graph[n].copy()
                if n in edges:
                    graph[n][here] = edges[n]
                else:
                    graph[n].pop(here, None)
        if here in graph:
            graph[here] = dict(edges)
        w["closures"] += len(old.keys() - edges.keys())
        # A blocked branch cannot disappear from the set of places still owed.
        known = set(s["graph"]).union(*s["graph"].values())
        require(known - {here} <= connected({**graph, here: edges}, here),
                "disconnected_pending_return")

    for obj in view["objects"]:
        prior = w["history"].get(obj["id"])
        if prior and prior["node"] != here:
            previous = prior["node"]
            require(type(obj["generation"]) is int and obj["generation"] > prior["object"]["generation"],
                    "ambiguous_relocation")
            w["inventory"][previous] = w["inventory"][previous].copy()
            w["inventory"][previous].pop(obj["id"], None)
            del w["history"][obj["id"]]
            w["dirty"] = sorted(set(w["dirty"]) | {previous})
            w["relocations"] += 1
    # If even the final inspection uncovers inventory drift, the initial
    # stations may already be stale. Re-arm once. Never use the evaluator's truth.
    if (s["adaptive"] and s["sweeps"] and not s["extended"] and here in s["inventory"]
            and s["inventory"][here] != {item["id"]: item for item in view["objects"]}):
        w.update(swept=None, extended=True)
    command = base.issue(w, view)
    s.update(w)
    return command


def run(site: InspectionSite, journal, identity, order):
    """One writer per station. Persist an intention before admission, never repeat an uncertain effect."""
    key = "inspect/" + digest(identity["operation_id"])
    trace = identity["trace_id"]
    payload = dict(identity=identity, order=order, site=site.site, consumer=VERSION)

    def commit(request, data, transition):
        return journal.apply(key, trace, request, data, transition)

    def start(s):
        require(s is None, "already_started")
        state = begin(key, trace, identity["binding"], site.site, order["text"], adaptive=True)
        state["parent"] = identity
        state["history_readings"] = {}
        return state, {"started": True}

    commit("start", payload, start)
    s = journal.load(key)
    require(s["consumer"] == VERSION and s["parent"] == identity, "wrong_consumer")
    while not s["report"]:
        frame = s["frame"]
        if s["pending"]:
            receipt = site.query(s["pending"]["operation_id"])
            if receipt is None:
                return None
        else:
            edit = site.edit(s["revision"])
            if edit is not None:
                def revise(state):
                    base.revise(state, edit, s["revision"])
                    return state, {"revision": state["revision"]}
                commit(f"edit/{s['revision']}", {"text": edit}, revise)
                s = journal.load(key)
                continue  # Drain the entire revision queue before proposing any action.
            sample, views = observe(site, s["cursor"])
            # A replay of the same intent may only read the original receipt.
            fresh = False

            def issue(state):
                nonlocal fresh
                fresh = True
                cmd = advance(state, sample, views)
                return state, {"command": cmd}

            c = commit(f"step/{frame}", {"view": sample, "views": views}, issue)["command"]
            if not c:
                s = journal.load(key)
                break
            if not fresh:
                return None
            receipt = site.execute(c)
            if receipt is None:
                return None

        def accept(state):
            base.acknowledge(state, receipt)
            entity = receipt["command"]["entity"]
            if entity:
                fact = state["facts"][entity["id"]]
                state["history_readings"].setdefault(entity["id"], {})[str(entity["generation"])] = deepcopy(fact)
            return state, {"frame": state["frame"]}

        commit(f"ack/{frame}", receipt, accept)
        s = journal.load(key)
    report = dict(deepcopy(s["report"]), history=deepcopy(s["history_readings"]))
    return dict(report=report, counters={k: s[k] for k in
                ("corrections", "relocations", "closures", "views", "sweeps", "frame", "revision")})
