"""SDD-182 local, serial policy. The site owns all effects and independent acceptance."""
from copy import deepcopy
from hashlib import sha256
import heapq

from edge_contracts.courier import PROVIDER, VERSION, amendment, parse
from edge_contracts.trace_content import encoded


def require(ok, code):
    if not ok:
        raise ValueError(code)


def identifier(value):
    return type(value) is str and 0 < len(value) <= 256 and value.isprintable() and value == value.strip()


def _route(site, start, goal, energy):
    """Search for a shortest feasible path through (station, charge) states.

    At every arrival enough energy must remain for the nearest dock plus reserve.
    A refill competes with travel at the site-defined refill cost.
    """
    graph, docks = site["graph"], site["docks"]
    costs, queue = {}, [(0, n) for n in docks]
    heapq.heapify(queue)
    while queue:
        d, node = heapq.heappop(queue)
        if node in costs:
            continue
        costs[node] = d
        for n, w in graph[node].items():
            if n not in costs:
                heapq.heappush(queue, (d+w, n))
    require(len(costs) == len(graph) and energy >= costs[start]+site["reserve"], "dock_unreachable")
    frontier = [(0, start, energy, "")]
    seen = {}
    while frontier:
        d, node, level, first = heapq.heappop(frontier)
        if node == goal:
            return first, level
        if level <= seen.get(node, -1):
            continue
        seen[node] = level
        if node in docks and level < site["capacity"]:
            heapq.heappush(frontier, (d+site["refill_cost"], node, site["capacity"], first or node))
        for n, w in graph[node].items():
            if level-w >= costs[n]+site["reserve"]:
                heapq.heappush(frontier, (d+w, n, level-w, first or n))
    raise ValueError("transfer_energy_infeasible")


def _start(ids, site, text):
    order = parse(text)
    require(type(site) is dict and set(site) == {"id", "graph", "home", "docks", "energy", "capacity",
            "reserve", "refill_cost"} and identifier(site["id"]), "invalid_site")
    graph = site["graph"]
    require(type(graph) is dict and 1 <= len(graph) <= 128 and all(identifier(k) and type(v) is dict
            for k, v in graph.items()), "invalid_map")
    require(all(n in graph and n != k and type(w) is int and 0 < w <= 4096
                and graph[n].get(k) == w for k, row in graph.items() for n, w in row.items()), "invalid_edge")
    require(all(type(site[k]) is int for k in ("reserve", "energy", "capacity", "refill_cost"))
            and 0 < site["reserve"] <= site["energy"] <= site["capacity"] <= 4096
            and 0 < site["refill_cost"] <= 4096, "invalid_energy")
    require(identifier(site["home"]) and type(site["docks"]) is list and 1 <= len(site["docks"]) <= len(graph)
            and all(identifier(x) and x in graph for x in site["docks"])
            and site["home"] in site["docks"], "invalid_docks")
    require(order["source"] in graph and order["destination"] in graph, "unknown_station")
    place, level = site["home"], site["energy"]
    for end in [order["source"], order["destination"], site["home"]]:
        _, level = _route(site, place, end, level)
        place = end
    return dict(ids=ids, site=site, order=order, revision=0, frame=0, here=site["home"], energy=site["energy"],
                phase="collect", item_id=None, pending=None, events={}, pickup=None, dropoff=None, report=None)


def _change(s, text, revision):
    require(type(revision) is int and revision == s["revision"] and revision < 16, "stale_revision")
    require(not s["pending"] and s["phase"] == "carry", "not_redirectable")
    goal = amendment(text)
    require(goal in s["site"]["graph"] and goal not in (s["order"]["destination"], s["order"]["source"]),
            "invalid_destination")
    _, energy = _route(s["site"], s["here"], goal, s["energy"])
    _route(s["site"], goal, s["site"]["home"], energy)
    s["order"]["destination"] = goal
    s["revision"] += 1


def _issue(s, view):
    require(not s["pending"] and not s["report"], "not_ready")
    phase, here, site, order = s["phase"], s["here"], s["site"], s["order"]
    held = s["item_id"] if phase == "carry" else None
    expected = dict(site=site["id"], frame=s["frame"], here=here, energy=s["energy"],
                    held=held, stopped=True, complete=True)
    require(type(view) is dict and set(view) == set(expected) | {"items"}
            and encoded({k: view[k] for k in expected}) == encoded(expected), "stale_or_lost_custody")
    items = view["items"]
    require(type(items) is dict and len(items) <= 128
            and all(identifier(k) and identifier(v) for k, v in items.items())
            and held not in items, "invalid_inventory")
    if phase == "return" and s["here"] == order["destination"]:
        require(items.get(s["item_id"]) == order["item"], "missing_delivery")
    goal = {"collect": order["source"], "carry": order["destination"], "return": site["home"]}[phase]
    target, item = here, s["item_id"]
    if here != goal:
        target, _ = _route(site, here, goal, s["energy"])
        kind = "charge" if target == here else "move"
    elif phase == "collect":
        matches = [k for k, label in items.items() if label == order["item"]]
        require(len(matches) == 1, "item_missing_or_ambiguous")
        kind, item = "pick", matches[0]
    elif phase == "carry":
        kind = "place"
    else:
        s["report"] = dict(status="candidate", **s["ids"], site=site["id"], order=order, item_id=item,
                           revision=s["revision"], pickup=s["pickup"], dropoff=s["dropoff"],
                           effects=s["frame"], returned=here)
        return
    require(s["frame"] < 4096, "budget_exhausted")
    op = sha256(encoded([s["ids"], site["id"], order, s["frame"], s["revision"]])).hexdigest()
    s["pending"] = dict(**s["ids"], site=site["id"], operation_id=op, kind=kind, frame=s["frame"],
                        origin=here, point=target, revision=s["revision"], item_id=item,
                        destination=order["destination"])


def _ack(s, receipt):
    cmd = s["pending"]
    require(cmd and type(receipt) is dict and set(receipt) == {"command", "event_id", "stopped", "position",
            "energy", "held", "witness"} and encoded(receipt["command"]) == encoded(cmd)
            and identifier(receipt["event_id"]) and receipt["event_id"] not in s["events"]
            and receipt["stopped"] is True and receipt["position"] == cmd["point"], "wrong_receipt")
    kind, evidence, level = cmd["kind"], receipt["witness"], s["energy"]
    if kind == "move":
        level -= s["site"]["graph"][s["here"]][cmd["point"]]
        require(evidence == "arrived", "not_arrived")
    elif kind == "charge":
        require(type(evidence) is dict and evidence.get("contact") is True
                and type(evidence.get("amps")) is list and len(evidence["amps"]) == 3
                and all(type(a) in (int, float) and 0 < a < float("inf") for a in evidence["amps"]), "charge")
        level = s["site"]["capacity"]
    elif kind == "pick":
        require(evidence == "lifted", "pickup_failed")
        s.update(phase="carry", item_id=cmd["item_id"], pickup=receipt["event_id"])
    else:
        require(kind == "place" and evidence == "supported", "release_failed")
        s.update(phase="return", dropoff=receipt["event_id"])
    require(type(receipt["energy"]) is int and receipt["energy"] == level, "energy_mismatch")
    require(receipt["held"] == (s["item_id"] if s["phase"] == "carry" else None), "custody_mismatch")
    s["events"][receipt["event_id"]] = cmd["operation_id"]
    s.update(frame=s["frame"]+1, here=cmd["point"], energy=level, pending=None)


class Courier:
    """Local provider. Replay reads current progress and never re-emits an intent."""

    def __init__(self, journal, task_id, trace_id, binding, operation_id):
        require(all(identifier(v) for v in (task_id, trace_id, binding, operation_id)), "invalid_identity")
        self._ids = dict(provider=PROVIDER, version=VERSION, task_id=task_id, trace_id=trace_id,
                         binding=binding, parent_operation_id=operation_id)
        self._journal = journal
        self.key = PROVIDER + "/" + sha256(encoded([task_id, operation_id])).hexdigest()
        self.draining = False

    def _checked(self, state):
        require(state and state["ids"] == self._ids, "wrong_checkpoint")
        return state

    @staticmethod
    def _status(s):
        return dict(frame=s["frame"], phase=s["phase"], revision=s["revision"],
                    pending=s["pending"]["operation_id"] if s["pending"] else None,
                    report=s["report"], destination=s["order"]["destination"])

    def read(self):
        return self._status(self._checked(self._journal.load(self.key)))

    def request(self, request_id, kind, **data):
        require(identifier(request_id), "invalid_request_id")
        require(not self.draining or kind == "ack", "draining")
        fields = {"start": {"site", "text"}, "step": {"view"}, "ack": {"receipt"}, "edit": {"text", "revision"}}
        require(kind in fields and set(data) == fields[kind], "bad_request")
        replayed = True

        def reduce(s):
            nonlocal replayed
            replayed = False
            if kind == "start":
                require(s is None, "order_exists")
                s = _start(self._ids, **data)
            else:
                self._checked(s)
                {"step": _issue, "edit": _change, "ack": _ack}[kind](s, **data)
            return s, dict(self._status(s), command=s["pending"] if kind == "step" else None)

        payload = dict(ids=self._ids, kind=kind, data=deepcopy(data))
        response = self._journal.apply(self.key, self._ids["trace_id"], request_id, payload, reduce)
        return dict(self.read(), command=None) if replayed else response
