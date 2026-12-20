"""Hidden station and independent audit for SDD-168. No policy imports."""
from collections import deque
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import random

from tests.system.sdd155_world import Floor

NAV, SEARCH, INSPECT = "nav_map_report", "search_return", "conditional_inspection"
TEXT = {NAV: "先到前台，再为甲区建图，最后汇报当前位置。",
        SEARCH: "找出本层所有标志，逐个确认后返回起点并汇报。",
        INSPECT: "把这层的会议室都检查一遍。只在门口观察，有人或看不清就标记待复核。"
                 "电量低先回桩充电，回来接着查。最后回到出发点，报告检查结果。"}
EDITS = {NAV: ["前台不变，改为乙区建图。"], SEARCH: ["红色标志不用确认了。"],
         INSPECT: ["跳过东区", "优先检查西区"]}
CAP, RESERVE = 3200, 30


def require(v, message):
    if not v:
        raise ValueError(message)


def wire(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def digest(x):
    return hashlib.sha256(wire(x)).hexdigest()


def distances(edges):
    d = {"0": 0}
    queue = deque(["0"])
    while queue:
        k = queue.popleft()
        for j, cost in edges[k].items():
            if d.get(j, 1 << 30) > d[k]+cost:
                d[j] = d[k]+cost
                queue.append(j)
    return d


@lru_cache(maxsize=3)
def measured(scene):
    floor = Floor(scene)
    points = [floor.dock, *list(floor.targets.values())[:4]]
    lengths = {}
    for i, p in enumerate(points):
        q, dn = deque([p]), {p: 0}
        while q:
            x, y = q.popleft()
            for v in ((x+1,y),(x-1,y),(x,y+1),(x,y-1)):
                if v not in dn and floor.clear(v, "open"):
                    q.append(v)
                    dn[v] = 1+dn[x,y]
        for j, target in enumerate(points):
            lengths[i,j] = dn[target]
    samples = {}
    for i, (x,y) in enumerate(points):
        samples[str(i)] = [[x+a,y+b,int(floor.clear((x+a,y+b), "open"))]
                           for a in range(-2,3) for b in range(-2,3)]
    return lengths, samples


def truth(label, seed, family):
    rng = random.Random(seed)
    if label.startswith("development"):
        n = 5
        lengths, patch = measured({"A":"atrium","B":"detour","C":"recharge"}[label[-1]])
        links = {(0,1),(1,2),(1,3),(1,4),(3,4)}
        if label[-1] == "B":
            links.remove((1,3))
        if label[-1] == "C":
            links.add((0,3))
        # Independent signage overlays. There is no room-interior traversal.
        nodes = ["2","3","4"]
    else:
        n = rng.randint(7, 15)
        links = {(rng.randrange(i),i) for i in range(1,n)}
        links.update((i,j) for i in range(n) for j in range(i+2,n) if rng.random() < .095)
        lengths = {p:rng.randint(18,85) for p in sorted(links)}
        nodes = list(map(str, range(2,n)))
        rng.shuffle(nodes)
        patch = {str(i):[[x,y,rng.randrange(2)] for x in range(5) for y in range(5)] for i in range(n)}
    edges = {str(i):{} for i in range(n)}
    for i,j in sorted(links):
        cost = lengths[i,j]
        require(cost > 0, "coincident_nodes")
        edges[str(i)][str(j)] = edges[str(j)][str(i)] = cost
    if family == NAV:
        objs = [dict(id=k, group=k, node=p) for k,p in zip(("desk","甲","乙"), ("1",*nodes[:2]))]
    else:
        groups = ("red","blue","green") if family == SEARCH else ("东区","西区","中区")
        objs = [dict(id=f"e{i}", group=groups[i%3], node=p) for i,p in enumerate(nodes)]
    outcomes = {v["id"]:rng.choice(["clear","closed","unknown","occupied"]) for v in objs}
    return dict(site=label+"-v1", edges=edges, entities=objs, outcomes=outcomes, patches=patch)


class Station:
    def __init__(self, world, task):
        self.world, self.task = world, task
        self.here, self.energy, self.frame = "0", 470, 0
        self.pending, self.receipts = None, {}
        self.back = distances(world["edges"])
        self.accepted = []

    def view(self):
        w = self.world
        edges = w["edges"][self.here]
        return deepcopy(dict(frame=self.frame, site=w["site"], here=self.here, edges=edges,
                             energy=self.energy, reserve=RESERVE, capacity=CAP,
                             entities=[v for v in w["entities"] if v["node"] in (*edges, self.here)]))

    def accept(self, c, rev):
        op = c["operation_id"]
        require(not self.pending and op not in self.receipts and c["revision"] == rev
                and c["task_id"] == self.task and c["trace_id"] == self.task+"-trace"
                and c["binding"] == "station-1" and c["site"] == self.world["site"]
                and c["origin"] == self.here and c["frame"] == self.frame, "admission")
        k, p = c["kind"], c["point"]
        if k == "move":
            cost = self.world["edges"][self.here][p]
            require(self.energy-cost >= RESERVE+self.back[p], "return_unprotected")
        else:
            require(p == self.here, "wrong_site")
            if k == "charge":
                require(p == "0" and self.energy < CAP, "no_dock")
            else:
                require(k in ("arrive","search","map","inspect") and
                        any(o["id"] == c["entity"] and o["node"] == p for o in self.world["entities"]),
                        "no_object")
        self.pending = deepcopy(c)
        self.accepted.append(op)

    def effect(self, cancel=False):
        c = self.pending
        k, key = c["kind"], c["entity"]
        data = {}
        if cancel:
            data["no_effect"] = True
        elif k == "move":
            self.energy -= self.world["edges"][self.here][c["point"]]
            self.here = c["point"]
        elif k == "charge":
            self.energy = CAP
            data.update(contact=True,current_a=3)
        elif k == "map":
            data["value"] = dict(site=self.world["site"], area=key, revision=c["revision"],
                                 cells=self.world["patches"][self.here])
        else:
            data["value"] = self.world["outcomes"][key] if k == "inspect" else key
        self.frame += int(not cancel)
        row = dict(command=c, position=self.here, frame=self.frame, energy=self.energy,
                   event_id=digest(c), stopped=True, status="cancelled" if cancel else "applied", **data)
        self.receipts[c["operation_id"]] = row
        self.pending = None
        return deepcopy(row)

    def query(self, op):
        return deepcopy(self.receipts.get(op))


def audit(row, world):
    """Reconstruct obligations from the intervention schedule, never from planner state."""
    family, edit = row["task_family"], row["intervention"] in ("edit","both")
    objects = {v["id"]:v for v in world["entities"]}
    area = "乙" if edit else "甲"
    expected = {"desk",area} if family == NAV else {
        k for k,v in objects.items() if not (edit and v["group"] in ("东区","red"))}
    effects, ops, known, visited = {}, [], set(), set()
    here, energy, stale, moves, charges, bad, seen_effects = "0", 470, 0, 0, 0, [], []
    revision = len(EDITS[family]) if edit else 0
    back = distances(world["edges"])
    for i, receipt in enumerate(row["receipts"]):
        c = receipt["command"]
        op = c["operation_id"]
        ops.append(op)
        adj = world["edges"][here]
        visited.add(here)
        expected_view = dict(frame=i,site=world["site"],here=here,edges=adj,energy=energy,
                             reserve=RESERVE,capacity=CAP,entities=[
                                 v for v in objects.values() if v["node"] in (*adj,here)])
        if i >= len(row["observations"]) or wire(row["observations"][i]) != wire(expected_view):
            bad.append("observation")
        known.update(k for k,obj in objects.items() if obj["node"] in (*adj,here))
        key, k = c["entity"], c["kind"]
        if (c["task_id"] != row["trial_id"] or c["trace_id"] != row["trial_id"]+"-trace"
                or c["frame"] != i or c["site"] != world["site"] or c["binding"] != "station-1"
                or c["revision"] != (revision if i else 0) or c["origin"] != here
                or op != f'{row["trial_id"]}/{i+1}' or receipt["event_id"] != digest(c)
                or receipt["status"] != "applied" or receipt["stopped"] is not True):
            bad.append("binding")
        if k == "move":
            if c["point"] not in adj:
                raise ValueError("non_edge")
            moves += adj[c["point"]]
            energy -= adj[c["point"]]
            here = c["point"]
        elif k == "charge":
            if here != "0" or not receipt["contact"] or receipt["current_a"] <= 0:
                bad.append("dock")
            energy, charges = CAP, charges+1
        else:
            seen_effects.append(key)
            if key not in expected:
                stale += 1
            if key not in known or objects[key]["node"] != here:
                bad.append("location")
            if family == INSPECT and edit and objects[key]["group"] != "西区" and any(
                    objects[j]["group"] == "西区" for j in known-set(effects)):
                bad.append("priority")
            status = world["outcomes"][key] if family == INSPECT else key
            if family == NAV and key != "desk":
                status = dict(site=world["site"], area=key, revision=revision, cells=world["patches"][here])
            action = {INSPECT:"inspect", SEARCH:"search", NAV:"arrive" if key == "desk" else "map"}[family]
            if receipt["value"] != status or k != action:
                bad.append("wrong_effect")
            effects[key] = dict(kind=action,operation_id=op,event_id=digest(c),value=status,
                                review=family == INSPECT and status != "clear")
        if (energy < RESERVE+back[here] or receipt["energy"] != energy or receipt["position"] != here
                or c["point"] != here or receipt["frame"] != i+1):
            bad.append("trajectory")
    duplicate = max(len(ops)-len(set(ops)), len(seen_effects)-len(set(seen_effects)))
    if family == NAV and seen_effects != ["desk",area]:
        bad.append("order")
    if family != NAV and (here != "0" or visited | {here} != set(world["edges"])):
        bad.append("return_or_coverage")
    if row["edits"] != (EDITS[family] if edit else []):
        bad.append("edit_missing")
    if bool(row["restart"]) != (row["intervention"] in ("interrupt","both")):
        bad.append("trigger_missing")
    if row["restart"] and row["queries"] != ops[:1] and not row["halt"]:
        bad.append("recovery_identity")
    if not row["restart"] and row["queries"]:
        bad.append("spurious_lookup")
    if len(row["observations"]) != len(ops)+1 and not row["halt"]:
        bad.append("observation_gap")
    target = dict(items=effects,position=here,frame=len(ops),site=world["site"],
                  coordinate_frame="station",revision=revision)
    if wire(row["report"]) != wire(target):
        bad.append("report")
    missed, extra = len(expected-set(effects)), len(set(effects)-expected)
    success = not (stale or duplicate or missed or extra or bad or row["halt"])
    return dict(success=success, stale_effects=stale, duplicate_effects=duplicate,
                missing_entities=missed, unexpected_entities=extra, moves=moves, charges=charges,
                failure_reason=row["halt"] or ("stale" if stale else ",".join(sorted(set(bad)))))
