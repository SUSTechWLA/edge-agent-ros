"""Deterministic isolated site. Never attach this in-memory executor to a physical device."""
from copy import deepcopy

from edge_contracts.courier import amendment
from edge_contracts.trace_content import encoded

from .policy import require


def layout():
    """Three docks with overlapping range. Each named edge has an integer energy cost."""
    graph = {"充电桩": {"仓库": 4, "中转桩": 6}, "中转桩": {"充电桩": 6, "东桩": 6},
             "东桩": {"中转桩": 6}, "仓库": {"充电桩": 4}}
    for name, cost in (("前台", 3), ("实验室", 4), ("车间", 2), ("办公室", 3)):
        graph["东桩"][name] = cost
        graph[name] = {"东桩": cost}
    return dict(id="sim.courier/1", graph=graph, home="充电桩", docks=["充电桩", "中转桩", "东桩"],
                capacity=12, energy=10, reserve=2, refill_cost=2)


class SimulatedSite:
    def __init__(self, *, redirect=None, site=None, inventory=None):
        self._site = deepcopy(site) if site is not None else layout()
        self._order = self._identity = None
        self._redirect = redirect
        self._target = None
        self._here, self._energy = self._site["home"], self._site["energy"]
        self._held, self._revision = None, 0
        self._stock = {n: {} for n in self._site["graph"]}
        initial = inventory if inventory is not None else {"仓库": {"A": "蓝色工具箱", "B": "红色工具箱"}}
        self._stock.update(deepcopy(initial))
        self._effects = {}
        self._taken = self._given = self._item = None
        self.draining = False
        self.queries = []

    def describe(self):
        return deepcopy(self._site)

    @property
    def receipts(self):
        return deepcopy(list(self._effects.values()))

    def authorize(self, identity, order):
        if self._identity is None:
            require(not self.draining and not self._effects, "site_unavailable")
            require(order["source"] in self._stock and order["destination"] in self._stock, "unknown_site")
            self._identity = deepcopy(identity)
            self._order = deepcopy(order)
            self._target = order["destination"]
        require(self._identity == identity and self._order == order, "wrong_authority")

    def view(self):
        return dict(site=self._site["id"], frame=len(self._effects), here=self._here, energy=self._energy,
                    held=self._held, stopped=True, complete=True, items=deepcopy(self._stock[self._here]))

    def edit(self, revision):
        return self._redirect if self._held and revision == 0 else None

    def query(self, operation_id):
        self.queries.append(operation_id)
        return deepcopy(self._effects.get(operation_id))

    def _actuate(self, command):
        return {"pick": "lifted", "place": "supported", "move": "arrived",
                "charge": dict(contact=True, amps=[2, 2, 2])}[command["kind"]]

    def execute(self, command):
        c, site = deepcopy(command), self._site
        op = c["operation_id"]
        if op in self._effects:
            require(encoded(self._effects[op]["command"]) == encoded(c), "operation_conflict")
            return deepcopy(self._effects[op])
        require(not self.draining and self._identity and all(c.get(k) == v for k, v in self._identity.items())
                and c["frame"] == len(self._effects) and c["site"] == site["id"]
                and c["origin"] == self._here, "not_authorized")
        kind, point, item = c["kind"], c["point"], c["item_id"]
        revision = self._revision
        target = self._target
        if self._held and self._redirect and revision == 0:
            target, revision = amendment(self._redirect), 1
        require(c["revision"] == revision and c["destination"] == target, "wrong_destination")
        require(kind == "move" or point == self._here, "unexpected_motion")
        require(kind == "pick" or item == self._item, "wrong_item")
        stock = self._stock[self._here]
        level = self._energy
        if kind == "move":
            require(point in site["graph"][self._here], "invalid_move")
            level -= site["graph"][self._here][point]
            require(level >= site["reserve"], "unsafe_discharge")
        elif kind == "charge":
            require(point in site["docks"] and level < site["capacity"], "wrong_dock")
            level = site["capacity"]
        elif kind == "pick":
            require(self._taken is None and point == self._order["source"]
                    and [k for k,v in stock.items() if v == self._order["item"]] == [item]
                    and sum(item in row for row in self._stock.values()) == 1, "invalid_pickup")
        else:
            require(kind == "place" and self._held and item == self._held and item not in stock
                    and point == target and self._given is None, "invalid_release")
        witness = self._actuate(c)
        event = "sim/" + op
        if kind == "pick":
            self._held, self._item, self._taken = item, item, event
            del stock[item]
        elif kind == "place":
            self._held, self._given = None, event
            stock[item] = self._order["item"]
        self._target, self._revision = target, revision
        self._here, self._energy = point, level
        receipt = dict(command=c, position=point, energy=level, held=self._held,
                       stopped=True, witness=witness, event_id=event)
        self._effects[op] = receipt
        return deepcopy(receipt)

    def verify(self, report):
        """Read the site's effects, final inventory and position without consulting policy state."""
        if not (report and self._taken and self._given and not self._held and self._here == self._site["home"]):
            return False
        if self._stock[self._target].get(self._item) != self._order["item"]:
            return False
        expected = dict(status="candidate", **self._identity, site=self._site["id"],
                        order=dict(self._order, destination=self._target), revision=self._revision,
                        effects=len(self._effects), returned=self._here, pickup=self._taken,
                        dropoff=self._given, item_id=self._item)
        return encoded(report) == encoded(expected)
