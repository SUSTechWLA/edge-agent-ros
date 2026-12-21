"""A local test authority with hidden inventory, changing topology and independently recorded effects."""
from copy import deepcopy
from threading import RLock
from edge_contracts.mission_order import digest, encode
from edge_contracts.courier import parse
from navigation.courier import SimulatedSite

INSPECT = "巡检所有排水泵和配电柜，异常时复核，低电回桩续办，最后返回汇报。"
DELIVER = "去仓库取蓝色工具箱，送到前台，低电回桩续办，最后返回汇报。"
TAUGHT = "逐个查验排水泵和配电柜，发现异常再核实，电不够就返桩续查，完成后回起点汇报。"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


class Floor:
    site = "floor-181"

    def __init__(self, identity, order, *, loss=False, occlusion=False, changes=True, edits=(), reopen=False):
        self.identity, self.labels = identity, order["labels"]
        self.labels = list(self.labels)
        self.edits, self.excluded, self.reopen = edits, [], reopen
        self.revision = 0
        self.here, self.energy = "0", 9
        self.edges = {"0":{"1":3,"2":4,"4":5}, "1":{"0":3,"2":3}, "2":{"0":4,"1":3,"3":2},
                      "3":{"2":2,"4":2}, "4":{"0":5,"3":2}}
        self.objects = {n:[] for n in self.edges}
        for i, label in enumerate(("排水泵","配电柜","压力表","排水泵"),1):
            self.objects[str(i)].append(dict(id=f"unit{i}", generation=1, label=label, zone="西区"))
        self.effects, self.readings, self.signals = {}, {}, []
        self.visited = {"0"}
        self.loss, self.occlusion, self.changes = loss, occlusion, changes
        self.queries, self.events, self.moves, self.charges = [], [], 0, 0

    def observe(self, cursor, viewpoint):
        visible = not self.occlusion and (self.here != "2" or viewpoint == -1)
        return dict(frame=len(self.effects), here=self.here, site=self.site, energy=self.energy,
                    capacity=16, reserve=2, objects=deepcopy(self.objects[self.here]) if visible else [],
                    edges=self.edges[self.here].copy(), complete=visible, changes=deepcopy(self.signals[cursor:]),
                    cursor=len(self.signals))

    def edit(self, revision):
        if not self.effects or revision == len(self.edits):
            return None
        return self.edits[revision]

    def query(self, op):
        self.queries.append(op)
        return deepcopy(self.effects.get(op))

    def execute(self, c):
        op = c["operation_id"]
        key = "inspect/" + digest(self.identity["operation_id"])
        check(c["origin"] == self.here and c["site"] == self.site and c["task_id"] == key
              and c["trace_id"] == self.identity["trace_id"] and c["binding"] == self.identity["binding"]
              and op == f"{key}/{len(self.effects)+1}" and op not in self.effects
              and c["frame"] == len(self.effects) and c["cursor"] == len(self.signals), "wrong_admission")
        check(c["revision"] == (len(self.edits) if self.effects else 0), "newer_instruction")
        while self.revision < c["revision"]:
            text = self.edits[self.revision]
            if text.startswith("追加检查「"):
                self.labels.append(text[5:-1])
            elif text.startswith("后续跳过区域「"):
                self.excluded.append(text[7:-1])
            else:
                raise ValueError("unrecognized_revision")
            self.revision += 1
        kind, obj = c["kind"], c["entity"]
        if kind == "move":
            self.energy -= self.edges[self.here][c["point"]]
            self.here = c["point"]
            check(self.energy >= 2, "empty_battery")
            self.moves += 1
            self.visited.add(self.here)
            value = "arrived"
        elif kind == "charge":
            check(self.here == "0" and self.energy < 16, "not_docked")
            self.charges += 1
            self.energy = 16
            value = dict(contact=True, current=2)
        else:
            check(obj in self.objects[self.here] and obj["label"] in self.labels
                  and obj["zone"] not in self.excluded, "unknown_entity")
            version = (obj["id"],obj["generation"])
            rec = self.readings.setdefault(version, dict(node=self.here,generation=obj["generation"]))
            check(kind not in rec and (kind=="inspect" or
                  (kind=="verify" and rec["inspect"]["value"]=="alert")), "duplicate_effect")
            value = ("alert" if obj["id"] in ("unit2","unit5") else "clear") if kind=="inspect" else "confirmed"
            rec[kind] = dict(value=value, event_id=digest(c), operation_id=op, revision=self.revision)
        result = dict(command=deepcopy(c), event_id=digest(c), stopped=True, position=self.here,
                      energy=self.energy, value=value)
        self.effects[op] = result
        if self.changes and self.here=="2" and "1" in self.visited and "moved" not in self.events:
            # Both ends acknowledge the moved identity. The extra pump has no notice.
            obj = self.objects["1"].pop()
            self.objects["2"].append(dict(obj,generation=2))
            self.objects["1"].append(dict(id="unit5", generation=1,label="排水泵",zone="西区"))
            self.signals.extend([dict(node="1",seq=1),dict(node="2",seq=2)])
            del self.edges["1"]["2"], self.edges["2"]["1"]
            self.events.extend(["moved","edge_closed","appeared"])
        if self.reopen and "edge_closed" in self.events and "reopened" not in self.events and self.here=="3":
            self.edges["1"]["2"] = self.edges["2"]["1"] = 3
            self.events.append("reopened")
        if kind=="charge" and self.charges==1 and self.changes:
            self.energy -= 1
            self.events.append("battery_loss")
        if kind=="charge" and self.loss:
            self.loss = False
            raise TimeoutError("lost_ack")
        return deepcopy(result)

    def verify(self, report):
        expected = {}
        for node, bucket in self.objects.items():
            for obj in bucket:
                if obj["label"] not in self.labels or obj["zone"] in self.excluded:
                    continue
                rec = self.readings.get((obj["id"],obj["generation"]))
                if not rec or rec["node"] != node or "inspect" not in rec:
                    return False
                if rec["inspect"]["value"]=="alert" and rec.get("verify",{}).get("value")!="confirmed":
                    return False
                expected[obj["id"]] = rec
        history = {}
        for (key, generation), record in self.readings.items():
            history.setdefault(key, {})[str(generation)] = record
        want = dict(status="candidate", current=expected, history=history, site=self.site,
                    revision=self.revision, nodes=len(self.edges),
                    frame=len(self.effects), effect_count=len(self.effects), as_of=len(self.signals))
        return self.here=="0" and self.visited==set(self.edges) and encode(report)==encode(want)


class Station:
    def __init__(self, *, mobile=None, reject=False, **floor):
        self.options, self.mobile, self.reject = floor, mobile, reject
        self.records, self.verified, self.checks = {}, set(), []
        self.lock = RLock()

    def reserve(self, identity, orders, index):
        with self.lock:
            op = identity["operation_id"]
            for stage in orders:
                if stage["kind"] == "deliver":
                    fields = parse(stage["text"])
                    check(fields["source"]=="仓库" and fields["destination"] in ("前台","实验室")
                          and fields["item"] in (("试件",) if self.mobile else ("蓝色工具箱","红色工具箱")),
                          "site_cannot_deliver")
                else:
                    check(stage["kind"] == "inspect" and set(stage["labels"]) <= {"排水泵","配电柜","压力表"},
                          "unknown_sensor_class")
            check(sum(item["kind"]=="deliver" for item in orders) <= 1, "unresolved_stock")
            if index:
                prior = f"{identity['task_id']}/step/{index}"
                check(prior in self.verified and self.records[prior][1] == orders, "prior_unverified")
            if op not in self.records:
                if orders[index]["kind"] == "deliver":
                    executor = self.mobile() if self.mobile else SimulatedSite(redirect="改送到实验室")
                else:
                    executor = Floor(identity, orders[index], **self.options)
                self.records[op] = deepcopy(identity), deepcopy(orders), index, executor
            original, stages, stage, executor = self.records[op]
            check(identity==original and stages==orders and stage==index, "reservation_conflict")
            return executor

    def verify(self, identity, order, report):
        with self.lock:
            op = identity["operation_id"]
            self.checks.append(op)
            original, stages, stage, executor = self.records[op]
            if self.reject or identity!=original or stages[stage]!=order or not executor.verify(report):
                return False
            self.verified.add(op)
            return True
