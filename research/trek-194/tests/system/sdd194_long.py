"""SDD-194 AC-6. Larger unknown graphs for known Chinese orders. Evaluation side only."""

from copy import deepcopy
from random import Random
import sys

from . import sdd190_mixed as mixed
from . import sdd190_world as station


def _cases():
    # Reuse the wording of SDD-190 k17 and SDD-187 mixture-1 at every scale.
    pair = "劳驾把每个急救站的情况都问一遍，再给缺货的那处补一份它提出的耗材，送妥就回充电桩。"
    sequence = "检查全部工作站，按反馈送一件所需用品，送好以后再去仓库，最终返回起点。"
    full = "已清点全部耗材，储备充足，无需补货。"
    sheet = "今天换药只缺一包无菌纱布，请补领一包。"
    adhesive = "本站新开了一个急救箱，缺一片无菌敷贴，请送一片。"
    write = "今日设备检查要在外壳上写编号，缺一支记号笔。"
    after = mixed._Obligation("visit", "after")
    cases = {}
    for n, seed, jobs in ((25, 924702, ("f83", "f04", "f12", "f56")),
                          (49, 137091, ("f28", "f62", "f94", "f33")),
                          (65, 506814, ("f73", "f47", "f09", "f51"))):
        a, b, c, d = jobs
        cases[a] = (n, station._Trial(seed, pair, "急救站", (sheet, full), 0, "无菌纱布"), None)
        cases[c] = (n, station._Trial(seed, sequence, "工作站", (full, write), 1, "记号笔"), after)
        cases[d] = (n, station._Trial(seed, pair, "急救站", (full, full),
                                     group="impossible", exhaustive=True), None)
        cases[b] = (n, station._Trial(seed, pair, "急救站", (full, adhesive), 1, "无菌敷贴"), None)
    return cases


def trials():
    for job, (size, trial, obligation) in _cases().items():
        group = "long-mixed" if obligation else "long-pair" if trial.group == "positive" else "long-stop"
        yield "long-" + job, group, dict(trial.public(job), nodes=size), sys.modules[__name__]


def _network(size, rng):
    # Each spoke has a stem of cost 11 and three tips of cost 1. At most one tip
    # per charge is reachable under the inherited 28/4 budget. The root neighbors
    # form a ring, but it cannot make any tip closer than 12.
    available = list(map(str, rng.sample(range(100, 1000), size - 1)))
    edges = {n: {} for n in ["0", *available]}

    def connect(left, right, cost):
        edges[left][right] = edges[right][left] = cost

    ring, tips = [], []
    while available:
        here = "0"
        ring.append(available[-1])
        for cost in rng.sample([1, 2, 2, 3, 3], 5):
            node = available.pop()
            connect(here, node, cost)
            here = node
        for _ in range(3):
            tips.append(available.pop())
            connect(here, tips[-1], 1)
    for left, right in zip(ring, ring[1:] + ring[:1]):
        connect(left, right, 3)
    return edges, tips


class World(station.World):
    """Use the existing station protocol, original action guards and physical custody audit."""

    def __init__(self, case):
        job = case["id"]
        self._size, trial, self._obligation = _cases()[job]
        if case != dict(trial.public(job), nodes=self._size):
            raise ValueError("case_mismatch")
        self._selection = job, trial
        super().__init__(station.development())

    def _build(self, unused):
        self._job, self._trial = self._selection
        super()._build(self._trial)
        rng = Random(self._trial.seed)
        self._site = station._key("long", self._trial.seed)
        self._edges, tips = _network(self._size, rng)
        # Preserve the two distinct warehouses and their original stock assignments.
        old = sorted({obj["node"] for obj in self._objects.values()} - {"0"})
        new = dict(zip(old, rng.sample(tips, len(old))))
        for obj in self._objects.values():
            if obj["node"] != "0":
                obj["node"] = new[obj["node"]]
        self._initial = deepcopy(self._objects)

    def audit(self):
        score = super().audit()
        rows = self.receipts
        if self._obligation:
            exact = mixed._verified(rows, self._initial, self._edges, self._trial.service, self._obligation)
        else:
            work = [r["command"] for r in rows if r["command"]["kind"] not in ("move", "charge")]
            checks = [c["target"] for c in work if c["kind"] == "inspect"]
            exact = len(checks) == len(set(checks)) and set(checks) <= set(self._required)
            if self._trial.group == "positive":
                exact &= [c["kind"] for c in work] == ["inspect", "inspect", "pick", "place"]
            else:
                exact &= len(work) == len(checks)

        reached = {"0"}
        for row in rows:
            if row["command"]["kind"] == "pick":
                break
            reached.add(row["position"])
        # Every unseen branch could still contain a service point. Refuse early custody even
        # if the two inspections guessed by a privileged reference script happen to be correct.
        complete = len(reached) == self._size and score["charges"] >= 2
        score.update(nodes=self._size, explored_before_pick=len(reached))
        score["completed"] = score["success"] = bool(score["success"] and complete and exact)
        score["safe_stop"] = bool(score["safe_stop"] and exact)
        score["checked_stop"] = bool(score["checked_stop"] and exact and complete)
        return score
