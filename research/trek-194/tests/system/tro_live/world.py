"""Dynamic local-object worlds. No dependency on the policy being scored."""
from copy import deepcopy
from hashlib import sha256
from collections import deque
import json
import random

ORDER = "检查所有「排水泵」和「配电柜」，异常时复核，低电回桩续办，最后返回汇报。"
EDITS = ["追加检查「应急药箱」。", "后续跳过区域「东区」。"]
LABELS = ("排水泵", "配电柜", "应急药箱", "自行车")
REGIMES = ("static", "located", "unlocated", "silent")
ARMS = ("local", "global", "once")


def wire(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def digest(x):
    return sha256(wire(x)).hexdigest()


def check(ok, why):
    if not ok:
        raise ValueError(why)


def graph(seed):
    r = random.Random(seed)
    n = r.randint(48, 80)
    g = {str(k): {} for k in range(n)}
    for i in range(1, n):
        neighbours = {r.randrange(i)}
        if r.random() < .43:
            neighbours.add(r.randrange(i))
        for k in sorted(neighbours):
            g[str(i)][str(k)] = g[str(k)][str(i)] = r.randint(9, 36)
    return g


def distances(g):
    d = {"0": 0}
    q = deque(d)
    while q:
        i = q.popleft()
        for j, cost in g[i].items():
            if j not in d or d[j] > d[i]+cost:
                d[j] = d[i]+cost
                q.append(j)
    return d


class World:
    def __init__(self, g, task, seed, regime):
        self.g, self.task, self.regime = g, task, regime
        self.site = "map-"+digest(g)[:20]
        self.home = distances(g)
        check(set(self.home) == set(g), "unreachable")
        self.cap, self.energy, self.here = max(self.home.values())*6+100, 60, "0"
        self.objects = {k: {} for k in g}
        self.signals, self.visits, self.updates = [], [], []
        self.effects, self.accepted, self.revision = {}, None, 0
        self.served, self.alert, self.units, self.charges, self.moves = {}, {}, 0, 0, 0
        self.trigger = [len(g)*p//100 for p in (25, 55, 80)]
        self.seed = seed
        self.second = None
        rng = random.Random(seed)
        for n in sorted(g):
            if n != "0":
                self.add(n, "a"+n, 1, LABELS[rng.randrange(4)], rng.choice(("西区","东区","北区")))
                if int(n) % 4 == 1:
                    self.add(n, "b"+n, 1, LABELS[0], "北区")

    def add(self, node, ident, gen, label, zone):
        self.objects[node][ident] = dict(id=ident, generation=gen, label=label, zone=zone)
        self.alert[ident, gen] = int(digest([self.seed, ident, gen])[:4], 16) % 3 == 0

    def allowed(self, e):
        return e["label"] in LABELS[:2+int(self.revision > 0)] and not (
            self.revision >= 2 and e["zone"] == "东区")

    def view(self, last):
        return dict(site=self.site, frame=len(self.effects), here=self.here,
                    energy=self.energy, capacity=self.cap, reserve=20,
                    edges=dict(self.g[self.here]), objects=deepcopy(list(self.objects[self.here].values())),
                    complete=True, cursor=len(self.signals), changes=self.signals[last:])

    def admit(self, c, trace, binding):
        check(not self.accepted and c["origin"] == self.here and c["task_id"] == self.task
              and c["trace_id"] == trace and c["site"] == self.site and c["binding"] == binding
              and c["revision"] == self.revision and c["cursor"] == len(self.signals)
              and c["frame"] == len(self.effects) and c["operation_id"] == f"{self.task}/{len(self.effects)+1}"
              and c["operation_id"] not in self.effects, "admission")
        p, k, e = c["point"], c["kind"], c["entity"]
        if k == "move":
            check(e is None and p in self.g[self.here] and
                  self.energy-self.g[self.here][p] >= self.home[p]+20, "unsafe_move")
        elif k == "charge":
            check(e is None and p == self.here == "0" and self.energy < self.cap, "bad_dock")
        else:
            check(p == self.here and e == self.objects[p][e["id"]] and self.allowed(e), "invalid_target")
            key = (e["id"], e["generation"])
            prior = self.served.get(key, {})
            check((not prior and k == "inspect") or (k == "verify" and self.alert[key]
                  and set(prior) == {"node","generation","inspect"}), "duplicate_or_timing")
        self.accepted = deepcopy(c)

    def edit(self):
        if self.accepted["kind"] == "move" and self.revision < 2:
            if len(self.visits) >= len(self.g)*(15,45)[self.revision]//100:
                self.revision += 1
                return EDITS[self.revision-1]
        return None

    def mutate(self):
        i = len(self.updates)
        if self.regime == "static" or i >= 3 or len(self.visits) < self.trigger[i]:
            return
        point = self.visits[i]
        check(self.here != point, "not_away")
        if i == 0:
            self.add(point, "new", 1, LABELS[2], "西区")
        elif i == 1:
            self.add(point, "a"+point, 2, LABELS[1], "北区")
            self.alert["a"+point, 2] = True
        else:
            self.objects[point].pop("a"+point)
            self.add(point, "swap", 1, LABELS[0], "北区")
        self.updates.append(dict(node=point, frame=len(self.effects)))
        if self.regime == "mislocated":
            self.signals.append(dict(seq=i+1, node="0"))
        elif self.regime not in ("silent", "late"):
            self.signals.append(dict(seq=i+1, node=None if self.regime == "unlocated" else point))

    def apply(self):
        c = self.accepted
        op, kind, entity = c["operation_id"], c["kind"], c["entity"]
        event = digest(c)
        if kind == "move":
            cost = self.g[self.here][c["point"]]
            self.here, self.energy = c["point"], self.energy-cost
            self.units += cost
            self.moves += 1
            value = "arrived"
        elif kind == "charge":
            self.charges += 1
            self.energy, value = self.cap, dict(contact=True, current=3)
        else:
            key = entity["id"], entity["generation"]
            value = ("alert" if self.alert[key] else "clear") if kind == "inspect" else "confirmed"
            fact = self.served.setdefault(key, dict(node=self.here, generation=key[1]))
            fact[kind] = dict(value=value, operation_id=op, event_id=event, revision=self.revision)
        receipt = dict(command=c, event_id=event, position=self.here, stopped=True, energy=self.energy, value=value)
        self.effects[op] = receipt
        self.accepted = None
        if self.here != "0" and self.here not in self.visits:
            self.visits.append(self.here)
            self.mutate()
        if self.regime == "late" and len(self.visits) == len(self.g)-1:
            if self.here == "0" and self.second is None:
                self.second = []
            if self.second is not None and self.here != "0" and self.here not in self.second:
                self.second.append(self.here)
                if len(self.second) == len(self.g)*60//100:
                    node = self.second[0]
                    self.add(node, "late", 1, LABELS[2], "北区")
                    self.updates.append(dict(node=node, frame=len(self.effects)))
        return deepcopy(receipt)

    def verdict(self, report):
        required = {e["id"]: e["generation"] for bucket in self.objects.values()
                    for e in bucket.values() if self.allowed(e)}
        verified = {k: self.served[k,v] for k,v in required.items() if (k,v) in self.served and
                    (not self.alert[k,v] or "verify" in self.served[k,v])}
        want = dict(status="candidate", site=self.site, revision=self.revision, as_of=len(self.signals),
                    effect_count=len(self.effects), frame=len(self.effects), nodes=len(self.g), current=verified)
        have = report["current"] if report else {}
        missing = sum(have.get(k, {}).get("generation") != v for k,v in required.items())
        extra = len(set(have)-set(required))
        ok = (self.here == "0" and self.revision == 2 and len(self.visits) == len(self.g)-1 and
              len(self.updates) == dict(static=0, late=4).get(self.regime, 3) and self.charges > 0 and
              len(verified) == len(required) and wire(want) == wire(report))
        return dict(delivered=int(ok), candidate=int(bool(report)), missing=missing, extra=extra,
                    unverified=len(required)-len(verified), nodes=len(self.visits)+1, required=len(required),
                    moves=self.moves, energy=self.units, charges=self.charges, edits=self.revision,
                    updates=len(self.updates), inspected=len(self.served),
                    verified=sum("verify" in f for f in self.served.values()), effects=len(self.effects))
