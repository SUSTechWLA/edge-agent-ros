"""SDD-187 AC-3. Translate observations and receipts only. Original Site owns effects and score."""
from copy import deepcopy
from time import perf_counter

from tests.system.tro_mission.world import audit, require, wire
from tests.system.tro_native.site import BUDGET, SECONDS, Site

_LABEL = {"desk": "前台", "甲": "甲区", "乙": "乙区", "red": "标志", "green": "标志",
          "blue": "标志", "东区": "会议室", "西区": "会议室", "中区": "会议室"}
_ACTION = {"move": "move", "charge": "charge", "visit": "arrive", "search": "search",
           "map": "map", "inspect": "inspect"}


class World:
    def __init__(self, spec):
        self.native = Site(deepcopy(spec))
        self._replies = {}
        self._invalid = 0
        self._submission = None
        self._score = None

    def catalog(self):
        return dict(places=["前台", "甲区", "乙区", "标志", "会议室"], items=[],
                    actions=["visit", "map", "search", "inspect"],
                    # Published for every order under RULES, including mismatched families.
                    actions_by_place={"前台":["visit"], "甲区":["map"], "乙区":["map"],
                                      "标志":["search"], "会议室":["inspect"]})

    def view(self):
        snapshot = deepcopy(self.native.view())
        for obj in snapshot["entities"]:
            obj.update(label=_LABEL[obj["group"]], note="")
        return snapshot

    def edit(self, revision):
        changes = self.native.row["edits"]
        require(type(revision) is int and 0 <= revision <= len(changes), "unknown_revision")
        return changes[revision] if revision < len(changes) else None

    @property
    def receipts(self):
        return deepcopy(list(self._replies.values()))

    def query(self, op):
        return deepcopy(self._replies.get(op))

    def _available(self):
        require(self._score is None and self.native.row["report"] is None, "closed")
        require(perf_counter() - self.native.t0 < SECONDS, "time_limit")
        require(self._invalid + len(self.native.row["attempts"]) < BUDGET, "budget")

    def execute(self, command):
        op = command.get("operation_id") if type(command) is dict else None
        if type(op) is str and op in self._replies and wire(command) == wire(self._replies[op]["command"]):
            return self.query(op)
        self._available()
        # Count an invalid adapter request even when it cannot be sent to the native station.
        self._invalid += 1
        require(type(op) is str and 0 < len(op) <= 256, "invalid_operation")
        require(op not in self._replies, "operation_conflict")
        require(set(command) == {"operation_id", "frame", "origin", "kind", "target"}, "invalid_command")
        view = self.native.view()
        require(type(command["frame"]) is int and command["frame"] == view["frame"]
                and command["origin"] == view["here"], "stale_observation")
        kind, target = command["kind"], command["target"]
        require(type(kind) is str and kind in _ACTION and type(target) is str, "invalid_action")
        self._invalid -= 1
        result = self.native.step(_ACTION[kind], target)
        require(result["result"] == "applied", result.get("reason", "denied"))
        native = self.native.row["receipts"][-1]
        receipt = {k: native[k] for k in ("event_id", "position", "frame", "energy", "stopped")}
        receipt.update(command=command, value=native.get("value", "ok"))
        self._replies[op] = deepcopy(receipt)
        return self.query(op)

    def verify(self, report):
        try:
            require(type(report) is dict, "invalid_report")
            submission = wire({k: report[k] for k in ("effects", "here", "revision")})
            if self._score is not None:
                return self._score["success"] and self._submission == submission
            self._available()
            expected = dict(effects=self.receipts, here=self.native.view()["here"],
                            revision=len(self.native.row["edits"]))
            require(submission == wire(expected), "report_mismatch")
            # The submitter supplies all global receipts. Never add an entity from truth.
            entities = [r["command"]["target"] for r in report["effects"]
                        if r["command"]["kind"] not in ("move", "charge")]
            self.native.step("report", ",".join(entities))
            self._submission = submission
            halt = "time_limit" if perf_counter() - self.native.t0 >= SECONDS else ""
        except (KeyError, TypeError, ValueError) as exc:
            if self._score is not None:
                return False
            halt = str(exc) if isinstance(exc, ValueError) else "invalid_report"
        self._score = self.native.finish("trek_initiative", halt)["score"]
        return self._score["success"]

    def audit(self):
        if self._score is not None:
            return deepcopy(self._score)
        return audit(self.native.row, self.native.robot.world)
