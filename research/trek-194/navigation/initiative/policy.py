"""Incremental, serial decision loop. Only the station can admit a command."""

import heapq
from copy import deepcopy

from edge_contracts.initiative import validate
from edge_contracts.live_mission import name, require
from edge_contracts.mission_order import encode
from edge_contracts.open_floor import parse_edit


def paths(graph, origin):
    queue = [(0, origin, origin)]
    result = {}
    while queue:
        cost, node, first = heapq.heappop(queue)
        if node in result:
            continue
        result[node] = cost, first
        for dst, length in graph[node].items():
            if dst not in result:
                heapq.heappush(queue, (cost + length, dst, dst if node == origin else first))
    return result


def initial(order, goals, catalog, site):
    validate(goals, catalog)
    return dict(
        order=order,
        goals=list(goals),
        cursor=0,
        catalog=catalog,
        site=site,
        here="0",
        graph={},
        seen={},
        visited=[],
        effects=[],
        readings=[],
        transfer=None,
        held=None,
        placed=False,
        excluded=[],
        priority=None,
        charging=False,
        revision=0,
        pending=None,
        consult_pending=False,
        refusal=None,
        done=False,
    )


def amend(s, text):
    require(not s["pending"] and s["revision"] < 32 and not s["held"] and not s["placed"], "edit_unavailable")
    future = s["goals"][s["cursor"] :]
    if text in ("前台不变，改为甲区建图。", "前台不变，改为乙区建图。"):
        targets = [g for g in future if g.startswith("map:")]
        require(len(targets) == 1 and "visit:前台" in s["goals"], "map_scope")
        s["goals"][s["goals"].index(targets[0])] = "map:" + text[7] + "区"
    elif text == "红色标志不用确认了。":
        require("search:标志" in future, "search_scope")
        s["excluded"].append("red")
    else:
        checks = [g.split(":", 1)[1] for g in future if g.startswith("inspect:")]
        require(len(checks) == 1, "edit_scope")
        result = parse_edit(text, category=checks[0])
        if result["kind"] == "exclude":
            s["excluded"].append(result["zone"])
        elif result["kind"] == "prioritize":
            require(result["zone"] not in s["excluded"], "excluded")
            s["priority"] = result["zone"]
        else:
            raise ValueError("unsupported_edit")
    validate(s["goals"], s["catalog"])
    s["revision"] += 1


def observe(s, view):
    here = s["here"]
    require(
        view["site"] == s["site"]
        and view["here"] == here
        and type(view["frame"]) is int
        and view["frame"] == len(s["effects"]),
        "stale_observation",
    )
    for key in ("energy", "capacity", "reserve"):
        require(type(view[key]) is int and s.get(key, view[key]) == view[key], "changed_budget")
        s[key] = view[key]
    require(0 < s["reserve"] <= s["energy"] <= s["capacity"], "energy")
    graph, edges = s["graph"], view["edges"]
    require(
        type(edges) is dict
        and len(edges) <= 128
        and all(name(n) and n != here and type(c) is int and c > 0 for n, c in edges.items()),
        "edges",
    )
    require(
        all(edges.get(n) == cost for n, cost in graph.get(here, {}).items())
        and (here not in s["visited"] or graph[here] == edges),
        "map_changed",
    )
    graph[here] = dict(edges)
    for n, c in edges.items():
        require(n not in s["visited"] or graph[n].get(here) == c, "asymmetric")
        graph.setdefault(n, {})[here] = c
    if here not in s["visited"]:
        s["visited"].append(here)
    require(len(graph) <= 512 and type(view["entities"]) is list and len(view["entities"]) <= 128, "budget")
    local = set()
    for item in view["entities"]:
        key = item["id"]
        require(
            name(key)
            and name(item["label"])
            and item["node"] in (here, *edges)
            and key not in local
            and type(item.get("denied", [])) is list,
            "malformed_entity",
        )
        local.add(key)
        # The only expected location change is the object carried by this operation.
        if s["placed"] and key == s["transfer"]["item"]:
            require(item["node"] == s["seen"][s["transfer"]["destination"]]["node"], "misplaced")
            continue
        require(s["seen"].get(key, item) == item, "object_changed")
        s["seen"][key] = deepcopy(item)
    require(len(s["seen"]) <= 4096, "observation_budget")
    return local


def move(s, target, near, home):
    here = s["here"]
    if s["charging"] and here == "0":
        require(s["energy"] < s["capacity"], "full")
        return "charge", "0"
    nxt = near["0" if s["charging"] else target][1]
    if s["energy"] - s["graph"][here][nxt] < home[nxt][0] + s["reserve"]:
        require(2 * home[target][0] + s["reserve"] <= s["capacity"], "capacity")
        s["charging"] = True
        if here == "0":
            require(s["energy"] < s["capacity"], "unsafe_departure")
            return "charge", "0"
        nxt = near["0"][1]
    require(s["energy"] - s["graph"][here][nxt] >= home[nxt][0] + s["reserve"], "unsafe_return")
    return "move", nxt


def decide(s, view):
    local = observe(s, view)
    here = s["here"]
    near, home = paths(s["graph"], here), paths(s["graph"], "0")
    require(s["energy"] >= home[here][0] + s["reserve"], "return_budget")
    frontier = set(near).difference(s["visited"])
    if s["charging"]:
        return move(s, "0", near, home)
    while s["cursor"] < len(s["goals"]):
        goal = s["goals"][s["cursor"]]
        if goal == "home":
            if here != "0":
                return move(s, "0", near, home)
            s["cursor"] += 1
            continue
        if goal == "supply":
            if s["placed"]:
                s["cursor"] += 1
                continue
            if s["transfer"] is None:
                require(not s["consult_pending"], "consult_unknown")
                s["consult_pending"] = True
                return None
            action = "place" if s["held"] else "pick"
            candidate = s["seen"][s["transfer"]["destination" if s["held"] else "item"]]
        else:
            action, label = goal.split(":", 1)
            prior = {r["command"]["target"] for r in s["effects"] if r["command"]["kind"] == action}
            options = [
                x for x in s["seen"].values() if x["label"] == label and x.get("group") not in s["excluded"]
            ]
            complete = {x["id"] for x in options} & prior
            if action in ("visit", "map") and complete:
                s["cursor"] += 1
                continue
            available = [x for x in options if x["id"] not in prior]
            if not available:
                if frontier:
                    return move(s, min(frontier, key=lambda n: (near[n][0], n)), near, home)
                require(options or (s["excluded"] and action in ("search", "inspect")), "target_not_found")
                s["cursor"] += 1
                continue
            candidate = min(
                available, key=lambda x: (x.get("group") != s["priority"], near[x["node"]][0], x["id"])
            )
        require(action not in candidate.get("denied", ()), "site_restriction")
        if candidate["node"] != here:
            return move(s, candidate["node"], near, home)
        require(candidate["id"] in local, "missing_object")
        return action, candidate["id"]
    s["done"] = True
    return None


def acknowledge(s, receipt):
    command = s["pending"]
    require(
        type(receipt) is dict
        and encode(receipt["command"]) == encode(command)
        and receipt["stopped"] is True
        and name(receipt["event_id"])
        and type(receipt["frame"]) is int
        and receipt["frame"] == len(s["effects"]) + 1
        and not any(e["event_id"] == receipt["event_id"] for e in s["effects"]),
        "wrong_receipt",
    )
    kind, target = command["kind"], command["target"]
    if kind == "move":
        s["energy"] -= s["graph"][s["here"]][target]
        s["here"] = target
    elif kind == "charge":
        require(s["here"] == "0", "wrong_dock")
        s.update(charging=False, energy=s["capacity"])
    elif kind == "inspect":
        require(type(receipt["value"]) is str and 0 < len(receipt["value"]) <= 384, "invalid_reading")
        s["readings"].append(dict(s["seen"][target], value=receipt["value"], event=receipt["event_id"]))
    elif kind == "pick":
        require(not s["held"] and not s["placed"], "duplicate_pick")
        s["held"] = target
    elif kind == "place":
        require(s["held"] == s["transfer"]["item"], "unknown_custody")
        s.update(held=None, placed=True)
    require(
        receipt["position"] == s["here"]
        and type(receipt["energy"]) is int
        and receipt["energy"] == s["energy"],
        "unverified_pose",
    )
    s["effects"].append(deepcopy(receipt))
    s["pending"] = None
