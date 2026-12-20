"""SDD-176. Optional local dependency scheduling over one SDD-168 mission ledger.

Each complete observation describes one station and its neighbours. There is
no dispatch or independent authority here. Callers own admission and evidence.
"""
from edge_contracts.trace_content import encoded
from . import continuation
from .journal import Journal

VERSION = "1.0.1"
PROVIDER = "trek.composite"
STATE_VERSION = f"{PROVIDER}/{VERSION}"
STAGES = ("arrive", "search", "map", "inspect")
FAMILY = {"arrive":"survey", "map":"survey", "search":"search", "inspect":"inspect"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def prerequisites(dependencies):
    """Validate the declared DAG before accepting a task. Map requires arrival."""
    require(type(dependencies) is dict and set(dependencies) == set(STAGES), "stages")
    for stage, parents in dependencies.items():
        require(type(parents) is list and all(p in STAGES for p in parents)
                and len(set(parents)) == len(parents), "parents")
    closure = {}
    while len(closure) < len(STAGES):
        ready = [k for k in STAGES if k not in closure and all(p in closure for p in dependencies[k])]
        require(ready, "cycle")
        for k in ready:
            closure[k] = set(dependencies[k]).union(*(closure[p] for p in dependencies[k]))
    require("arrive" in closure["map"], "arrival_required")
    return {k:sorted(parents) for k, parents in closure.items()}


def _advance(s, view):
    require(s["pending"] is None and s["report"] is None, "not_idle")
    require(set(view) == {"site", "here", "frame", "edges", "energy", "reserve", "capacity", "entities"}
            and type(view["entities"]) is list and len(view["entities"]) <= 16, "view")
    keys = set()
    for item in view["entities"]:
        require(type(item) is dict and set(item) == {"id", "role", "group", "node"}
                and item["role"] in STAGES and item["node"] == view["here"]
                and type(item["id"]) is str and item["id"] not in keys, "invalid_item")
        key, role = item["id"], item["role"]
        require((key == "desk") == (role == "arrive") and (key in ("甲", "乙")) == (role == "map"),
                "reserved_id")
        keys.add(key)
    continuation.observe(s, view)
    graph = s["graph"]
    require(len(set(graph).union(*graph.values())) <= 512 and len(s["seen"]) <= 8192, "capacity")
    require(keys == {k for k,v in s["seen"].items() if v["node"] == s["here"]}, "incomplete_station")
    closed = all(n in graph for row in graph.values() for n in row)
    tasks = {k:[] for k in STAGES}
    for item in s["seen"].values():
        if item["role"] != "map" or item["id"] == s["area"]:
            tasks[item["role"]].append(item)
    remaining = {k:[v for v in items if v["id"] not in s["done"]] for k, items in tasks.items()}
    if closed:
        require(all(tasks.values()), "missing_role")
    completed = {k for k in STAGES if tasks[k] and not remaining[k]
                 and (closed or k not in ("search", "inspect"))}
    ready = [k for k in STAGES if k not in completed and completed.issuperset(s["requires"][k])]
    require(ready or len(completed) == len(STAGES), "no_progress")
    # When permitted, do work at the current site before travelling. Do not
    # pass the controller an object outside the selected dependency frontier.
    on_site = [k for k in ready if any(v["node"] == s["here"] for v in remaining[k])]
    active = (on_site or ready or ["inspect"])[0]
    s["rule"]["family"] = FAMILY[active]
    result = continuation.decide(s, view, lambda _: remaining[active])
    if "report" in result:
        require(len(completed) == len(STAGES) and s["here"] == "0", "premature_report")
    else:
        require(s["frame"] < 2048 and result["kind"] in (active, "move", "charge"), "wrong_stage")
    return result


def _ack(s, witness):
    require(s["pending"] and encoded(witness.get("command")) == encoded(s["pending"])
            and witness.get("status") == "applied", "unbound_effect")
    if s["pending"] and s["pending"]["kind"] == "map":
        sample = witness.get("value")
        require(type(sample) is dict and type(sample.get("cells")) is list, "map_evidence")
        cells = sample["cells"]
        require(len(cells) == 25 and all(type(c) is list and len(c) == 3
                and all(type(n) is int for n in c) and c[2] in (0, 1) for c in cells)
                and {(x,y) for x,y,_ in cells} == {(x,y) for x in range(-2,3) for y in range(-2,3)},
                "map_evidence")
    continuation.settle(s, witness)


class Session:
    """Single-writer local interface. Restart with the original journal and identities."""
    def __init__(self, journal: Journal, task, trace, binding):
        self.journal, self.task, self.trace, self.binding = journal, task, trace, binding
        self.draining = False

    def _check(self, state):
        require(state and (state["task_id"], state["trace_id"], state["binding"],
                state.get("version"), state.get("continuation_version")) ==
                (self.task, self.trace, self.binding, STATE_VERSION, continuation.VERSION), "binding")
        return state

    @staticmethod
    def _status(s):
        return dict(frame=s["frame"], pending=s["pending"]["operation_id"] if s["pending"] else None,
                    report=s["report"])

    def read(self):
        return self._status(self._check(self.journal.load(self.task)))

    def request(self, request_id, kind, **data):
        require(not self.draining or kind == "ack", "draining")
        require(kind in ("start", "step", "ack"), "request")
        replay = True

        def reduce(state):
            nonlocal replay
            replay = False
            if kind == "start":
                require(state is None and set(data) == {"site", "area", "dependencies"}
                        and data["area"] in ("甲", "乙"), "invalid_start")
                required = prerequisites(data["dependencies"])
                text = f"先到前台，再为{data['area']}区建图，最后汇报当前位置。"
                state = continuation.start(self.task, self.trace, self.binding, text, data["site"])
                state.update(requires=required, area=data["area"], version=STATE_VERSION,
                             continuation_version=continuation.VERSION)
            else:
                self._check(state)
                if kind == "step":
                    require(set(data) == {"view"}, "step")
                    return state, _advance(state, data["view"])
                require(set(data) == {"witness"} and type(data["witness"]) is dict, "ack")
                _ack(state, data["witness"])
            return state, self._status(state)

        # Journal matches request IDs before invoking the reducer. A checkpoint
        # guard alone would let a different provider receive a cached command.
        payload = dict(provider=PROVIDER, version=VERSION, continuation_version=continuation.VERSION,
                       kind=kind, binding=self.binding, data=data)
        result = self.journal.apply(self.task, self.trace, request_id, payload, reduce)
        return dict(self.read(), replayed=True) if replay else result
