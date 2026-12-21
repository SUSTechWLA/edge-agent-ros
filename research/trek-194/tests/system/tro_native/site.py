"""Public station interface and two methods' common task information."""
import json
from time import perf_counter

from navigation.open_floor import continuation
from tests.system.tro_mission.world import (EDITS, NAV, SEARCH, INSPECT, Station,
                                            TEXT, audit, digest, require, truth)

MODEL = "qwen2.5:1.5b"
WEIGHT = "65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b"
URL = "http://127.0.0.1:17575"
BUDGET = 48
SECONDS = 90
TOKENS = 256
WINDOW = 16384
VERSION = "sdd175.v1"
KEYS = ("move", "charge", "arrive", "map", "search", "inspect", "report")
TOOL = dict(type="object", properties={
    "action": dict(type="string", enum=list(KEYS), description="下一步动作"),
    "target": dict(type="string", description="move 填相邻节点号，业务动作填实体 id，charge 填 0，report 填已完成的实体 id，以逗号分隔")
}, required=["action", "target"], additionalProperties=False)
RULES = """你在未知楼层的充电桩 0。请立即调用 station 工具，逐步执行工单。每次只选一个动作，按返回的新信息继续调用工具。仅输出文字不算执行。
move 的 target 必须是当前 edges 的相邻节点号。边权为耗电量。返回桩 0 后可 charge，始终保留返桩电量及 30 余量。
业务动作必须先到实体 node，target 填实体 id。前台用 arrive，区域用 map，标志用 search，会议室用 inspect。每个实体只执行一次。
按工单决定要做的动作。找全或检查全层须走遍所有节点并回 0。注意 edits 是执行中的新指令，以最新要求为准。
完成后必须调用 report，target 填已完成实体 id，以英文逗号分隔，测量结果及位置自动随回执附上。报告后结束。最多 48 个动作含报告。"""
PROBE = "仅移动一步到相邻节点 1。现在调用 station，action 为 move，target 为 1。成功后停止。"


def design(pilot=False):
    result = []
    for layout, seed in (("development-A", 4104067173), ("native-generated", 175001)):
        for family in (NAV, SEARCH, INSPECT):
            for edit in ("none", "edit"):
                if pilot and (layout != "development-A" or family != NAV):
                    continue
                idx = len(result)
                result.append(dict(trial_id=f"N{idx+1:02}", layout=layout, seed=seed, task_family=family,
                                   intervention=edit, text=TEXT[family], probe=False))
    if pilot:
        result.insert(0, dict(result[0], trial_id="probe", text=PROBE, probe=True))
    return result


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


class Site:
    def __init__(self, spec):
        world = truth(spec["layout"], spec["seed"], spec["task_family"])
        self.robot = Station(world, spec["trial_id"])
        self.spec = spec
        self.row = dict(spec, world_sha256=digest(world), receipts=[], observations=[self.robot.view()],
                        edits=[], queries=[], restart=None, halt="", report=None, attempts=[])
        self.items = {}
        self.t0 = perf_counter()

    def view(self):
        return self.row["observations"][-1]

    def message(self):
        view = self.view()
        return dict(here=view["here"], edges=view["edges"], energy=view["energy"],
                    entities=view["entities"], edits=self.row["edits"][:],
                    visited=sorted({v["here"] for v in self.row["observations"]}), done=sorted(self.items))

    def prompt(self):
        return RULES+"\n当前观测 "+compact(self.message())+"\n工单 "+self.spec["text"]

    def step(self, action, target):
        row, sim = self.row, self.robot
        require(len(row["attempts"]) < BUDGET and row["report"] is None, "budget_or_closed")
        attempt = dict(action=action, target=target, frame=sim.frame)
        row["attempts"].append(attempt)
        spec, task = self.spec, self.spec["trial_id"]
        if action == "report":
            ids = [s.strip() for s in target.split(",")] if target else []
            row["report"] = dict(items={key: self.items.get(key) for key in ids},
                                 position=sim.here, frame=sim.frame, site=sim.world["site"],
                                 coordinate_frame="station", revision=len(row["edits"]))
            attempt["result"] = "submitted"
            return dict(result="submitted")
        try:
            require(action in KEYS and isinstance(target, str), "invalid_action")
            obj = None
            if action == "move":
                require(target in self.view()["edges"], "choose_an_adjacent_node")
            elif action == "charge":
                require(target == "0" and sim.here == "0", "not_at_dock")
            else:
                obj = target
                require(any(x["id"] == obj and x["node"] == sim.here for x in self.view()["entities"]),
                        "entity_not_here")
                require(action == {NAV: "arrive" if obj == "desk" else "map",
                                   SEARCH: "search", INSPECT: "inspect"}[spec["task_family"]], "wrong_action")
            command = dict(task_id=task, trace_id=task+"-trace", binding="station-1", revision=len(row["edits"]),
                           site=sim.world["site"], frame=sim.frame, origin=sim.here,
                           point=target if action == "move" else sim.here, kind=action, entity=obj,
                           operation_id=f"{task}/{sim.frame+1}")
            sim.accept(command, len(row["edits"]))
        except ValueError as exc:
            attempt["result"] = "denied"
            attempt["reason"] = str(exc)
            return dict(result="denied", reason=str(exc), **self.message())
        if sim.frame == 0 and spec["intervention"] == "edit" and action == "move":
            row["edits"] = EDITS[spec["task_family"]][:]
        receipt = sim.effect()
        row["receipts"].append(receipt)
        row["observations"].append(sim.view())
        if obj is not None:
            self.items[obj] = dict(kind=action, operation_id=command["operation_id"],
                                   event_id=receipt["event_id"], value=receipt["value"],
                                   review=action == "inspect" and receipt["value"] != "clear")
        attempt["result"] = "applied"
        return dict(result="applied", value=receipt.get("value"), **self.message())

    def finish(self, method, halt=""):
        row = self.row
        row.update(method=method, elapsed=round(perf_counter()-self.t0, 4))
        row["halt"] = halt or ("" if row["report"] is not None else
                               "budget" if len(row["attempts"]) >= BUDGET else "no_report")
        row["score"] = audit(row, self.robot.world)
        return row


def trek(spec):
    site = Site(spec)
    task = spec["trial_id"]
    state = continuation.start(task, task+"-trace", "station-1", spec["text"], site.view()["site"])
    for _ in range(BUDGET):
        if perf_counter()-site.t0 >= SECONDS:
            return site.finish("trek", "time_limit")
        decision = continuation.decide(state, site.view())
        if "report" in decision:
            site.step("report", ",".join(decision["report"]["items"]))
            require(decision["report"] == site.row["report"], "unequal_report")
            break
        result = site.step(decision["kind"], decision["entity"] or decision["point"])
        if result["result"] != "applied":
            return site.finish("trek", "denied")
        require(decision == site.row["receipts"][-1]["command"], "unequal_binding")
        for edit in site.row["edits"][state["revision"]:]:
            continuation.amend(state, edit, state["revision"])
        continuation.settle(state, site.row["receipts"][-1])
    return site.finish("trek")
