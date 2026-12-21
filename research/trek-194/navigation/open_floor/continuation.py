"""Serial mission decisions for an opt-in, local, discrete station (SDD-168).

No robot actuator, service discovery or world access. Only the station may admit
an intent. The caller owns the provisioned binding and the sole dispatch loop.
"""
from __future__ import annotations

import heapq
import re
from copy import deepcopy

from edge_contracts.open_floor import parse_edit, parse_order
from .journal import Journal

VERSION = "1.0.0"


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _id(value):
    return type(value) is str and value.isprintable() and 0 < len(value) <= 128


def start(task, trace, binding, text, site):
    check(all(_id(x) for x in (task, trace, binding, site)), "identity")
    if re.fullmatch("先到前台，再为[甲乙]区建图，最后汇报当前位置。", text):
        rule = dict(family="survey", area=text[7], excluded=None, priority=None)
    elif text == "找出本层所有标志，逐个确认后返回起点并汇报。":
        rule = dict(family="search", excluded=None, priority=None)
    else:
        rule = dict(family="inspect", category=parse_order(text)["category"],
                    excluded=None, priority=None)
    return dict(task_id=task, trace_id=trace, binding=binding, site=site,
                version=VERSION, rule=rule, revision=0, seq=0, done={}, seen={},
                witnesses=[], graph={}, here="0", pending=None, charging=False, frame=0, report=None)


def amend(s, text, revision):
    check(s["report"] is None and type(revision) is int and s["revision"] == revision, "stale_edit")
    r = s["rule"]
    if r["family"] == "survey":
        check(text in ("前台不变，改为甲区建图。", "前台不变，改为乙区建图。"), "bad_edit")
        check(not any(v["kind"] == "map" for v in s["done"].values()), "already_mapped")
        change = {"area": text[7]}
    elif r["family"] == "search":
        check(text in ("红色标志不用确认了。", "恢复确认红色标志。"), "bad_edit")
        change = {"excluded": None if text.startswith("恢复") else "red"}
    else:
        edit = parse_edit(text, category=r["category"])
        if edit["kind"] == "status":
            return
        zone = edit["zone"]
        if edit["kind"] == "include":
            check(zone == r["excluded"], "not_excluded")
            change = {"excluded": None}
        elif edit["kind"] == "exclude":
            check(r["excluded"] in (None, zone), "one_exclusion_only")
            change = {"excluded": zone}
            if r["priority"] == zone:
                change["priority"] = None
        else:
            check(edit["kind"] == "prioritize" and zone != r["excluded"], "bad_priority")
            change = {"priority": zone}
    if s["pending"] and s["pending"]["kind"] not in ("move", "charge"):
        raise ValueError("resolve_in_flight_first")
    r.update(change)
    s["revision"] += 1


def observe(s, view):
    check(view["site"] == s["site"] and view["here"] == s["here"]
          and type(view["frame"]) is int and view["frame"] == s["frame"], "stale_view")
    here = s["here"]
    edges = view["edges"]
    check(type(edges) is dict and all(_id(k) and k != here and type(d) is int and d > 0
                                      for k, d in edges.items()), "bad_edges")
    check(here not in s["graph"] or s["graph"][here] == edges, "map_changed")
    for k, distance in edges.items():
        check(k not in s["graph"] or s["graph"][k].get(here) == distance, "asymmetric")
    s["graph"][here] = edges
    for item in view["entities"]:
        key = item["id"]
        check(_id(key) and item["node"] in (here, *edges) and _id(item["group"])
              and s["seen"].get(key, item) == item, "entity_conflict")
        s["seen"][key] = item
    check(all(type(view[k]) is int for k in ("energy", "capacity", "reserve"))
          and 0 < view["reserve"] <= view["energy"] <= view["capacity"], "bad_energy")
    if "energy" in s:
        check(all(view[k] == s[k] for k in ("energy", "reserve", "capacity")), "energy_conflict")
    s.update({k: view[k] for k in ("energy", "reserve", "capacity")})


def _paths(s, source):
    graph = {k: dict(v) for k, v in s["graph"].items()}
    for k, row in s["graph"].items():
        for j, weight in row.items():
            graph.setdefault(j, {})[k] = weight
    settled, todo = {}, [(0, source, source)]
    while todo:
        distance, node, first = heapq.heappop(todo)
        if node in settled:
            continue
        settled[node] = (distance, first)
        for j, weight in graph[node].items():
            if j not in settled:
                heapq.heappush(todo, (distance + weight, j, j if node == source else first))
    return settled


def targets(s):
    r = s["rule"]
    if r["family"] == "survey":
        group = "desk" if "desk" not in s["done"] else r["area"]
        if group in s["done"]:
            return []
        return [v for v in s["seen"].values() if v["group"] == group]
    return [v for k, v in s["seen"].items() if k not in s["done"] and v["group"] != r["excluded"]]


def decide(s, view, eligible=targets):
    check(s["report"] is None and s["pending"] is None, "not_idle")
    observe(s, view)
    here = s["here"]
    path, back = _paths(s, here), _paths(s, "0")
    check(back[here][0]+s["reserve"] <= s["energy"], "no_safe_return")
    r = s["rule"]
    choices = eligible(s)
    kind, entity, goal = "move", None, here
    if s["charging"]:
        goal = "0"
    elif choices:
        item = min(choices, key=lambda v: (v["group"] != r["priority"], path[v["node"]][0], v["id"]))
        goal = item["node"]
        if here == goal:
            entity = item["id"]
            kind = ("arrive" if entity == "desk" else "map") if r["family"] == "survey" else r["family"]
    else:
        frontier = set(path).difference(s["graph"])
        if r["family"] == "survey" and r["area"] in s["done"]:
            goal = here
        elif frontier:
            goal = min(frontier, key=lambda k: (path[k][0], k))
        else:
            check(r["family"] != "survey", "missing_survey_station")
            goal = "0"
        if goal == here:
            s["report"] = dict(items=deepcopy(s["done"]), position=here, frame=s["frame"],
                               revision=s["revision"], site=s["site"], coordinate_frame="station")
            return {"report": s["report"]}
    if kind == "move":
        step = path[goal][1]
        if step != here and s["energy"]-s["graph"][here][step] < back[step][0]+s["reserve"]:
            check(s["energy"] < s["capacity"] and 2*back[step][0]+s["reserve"] <= s["capacity"],
                  "capacity")
            s["charging"] = True
            step = path["0"][1]  # first hop from here, not the first hop out of the dock
        if step == here:
            check(here == "0" and s["charging"] and s["energy"] < s["capacity"], "no_progress")
            kind = "charge"
    else:
        step = here
    s["seq"] += 1
    command = {k: s[k] for k in ("task_id", "trace_id", "binding", "revision", "site", "frame")}
    command.update(kind=kind, entity=entity, point=step, origin=here,
                   operation_id=f'{s["task_id"]}/{s["seq"]}')
    s["pending"] = command
    return deepcopy(command)


def settle(s, witness):
    c = s["pending"]
    check(c is not None and witness["command"] == c and witness["stopped"] is True
          and _id(witness["event_id"]) and witness["event_id"] not in s["witnesses"]
          and type(witness["frame"]) is int
          and type(witness["energy"]) is int, "unbound_effect")
    if witness["status"] == "cancelled":
        check(witness["no_effect"] is True and witness["position"] == s["here"]
              and witness["energy"] == s["energy"] and witness["frame"] == s["frame"], "unsafe_cancel")
        s["witnesses"].append(witness["event_id"])
        s["pending"] = None
        return
    check(witness["status"] == "applied" and witness["position"] == c["point"]
          and witness["frame"] == c["frame"]+1, "effect_unknown")
    expected = s["energy"]
    if c["kind"] == "move":
        expected -= s["graph"][s["here"]][c["point"]]
    if c["kind"] == "charge":
        check(witness["contact"] is True and type(witness["current_a"]) in (float,int)
              and 0 < witness["current_a"] < float("inf"), "bad_contact")
        expected = s["capacity"]
    check(expected == witness["energy"], "energy_mismatch")
    if c["entity"] is not None:
        key = c["entity"]
        value = witness["value"]
        check(key not in s["done"] and s["seen"][key]["node"] == c["point"], "already_done")
        if c["kind"] == "map":
            cells = value["cells"]
            check(type(cells) is list and len(cells) == 25
                  and all(type(v) is list and len(v) == 3 and all(type(i) is int for i in v)
                          and v[2] in (0, 1) for v in cells)
                  and len({(x,y) for x,y,_ in cells}) == 25, "incomplete_patch")
            check(value["area"] == key and value["site"] == s["site"]
                  and value["revision"] == c["revision"], "bad_map")
        elif c["kind"] == "inspect":
            check(value in ("clear", "occupied", "unknown", "closed"), "bad_view")
        else:
            check(value == key, "bad_target")
        s["done"][key] = dict(kind=c["kind"], operation_id=c["operation_id"],
                              event_id=witness["event_id"], value=value,
                              review=c["kind"] == "inspect" and value != "clear")
    s["witnesses"].append(witness["event_id"])
    s.update(pending=None, here=c["point"], energy=expected, frame=witness["frame"])
    if c["kind"] == "charge":
        s["charging"] = False


class Session:
    """An opt-in consumer calls this API in a serial dispatch loop."""

    def __init__(self, journal: Journal, task, trace, binding):
        self.journal, self.task, self.trace, self.binding = journal, task, trace, binding
        self.draining = False

    def read(self):
        state = self.journal.load(self.task)
        check(state and (state["trace_id"], state["binding"], state["version"])
              == (self.trace, self.binding, VERSION), "unavailable")
        return state

    def request(self, request_id, kind, **data):
        def apply(s):
            check(not self.draining or kind == "ack", "draining")
            if kind == "start":
                check(s is None, "already_started")
                s = start(self.task, self.trace, self.binding, **data)
            else:
                check(s and (s["binding"], s["version"]) == (self.binding, VERSION), "unavailable")
                if kind == "step":
                    return s, decide(s, data["view"])
                if kind == "edit":
                    amend(s, **data)
                elif kind == "ack":
                    settle(s, data["witness"])
                else:
                    raise ValueError("bad_kind")
            return s, dict(revision=s["revision"], frame=s["frame"])
        check(not self.draining or kind == "ack", "draining")
        return self.journal.apply(self.task, self.trace, request_id,
                                  dict(binding=self.binding, version=VERSION, kind=kind, data=data), apply)
