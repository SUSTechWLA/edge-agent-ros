"""SDD-190 AC-7. Separate sealed station data with independent compound-task scoring."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from . import sdd190_world as station

_SOURCE = "7b6b01a9cd0b881f49d2b8e949df7a54894e97b395d1c2724a656998f3466811"


@dataclass(frozen=True)
class _Obligation:
    activity: str
    timing: str


def _trials():
    if sha256(Path(station.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != _SOURCE:
        raise ValueError("station_version_changed")
    # Independently authored requirements. Do not derive a reference from a submitted plan.
    message_a = "麻烦先去任意一间仓库报个到，再逐个检查维修点的班前物资。等都问清楚了，给报缺的那个点送一份它需要的用品，最后回桩。"
    message_b = "请把工作站都检查一遍，收齐反馈以后再挑一处仓库建图。图做完了，照缺料那边的要求送一件过去，只有找不到首选才用备选。办妥回到充电桩。"
    message_c = "今天要核查所有包装台的用具，查完统一给有缺口的那台送一件合用的。送到之后再去一家仓库签到，签完回桩就好。"
    message_d = "这趟先给一间仓库建图，接着把各个保洁站检查一下。等所有站的情况都有了，选一件符合现场用途的东西送去缺货的站，结束后回充电桩。"
    stocked_a = "班前清单逐项对过，急救包和个人用品都齐了。"
    cloth = "班前急救包少一份无菌棉纱织成的方巾，要求不带胶。带粘边的敷贴还有余量。"
    cover = "班前急救包少一片四周自带粘边的无菌敷料，普通纱布的数量已经够了。"
    stocked_b = "样本编号已经印好，本处不需要再领任何耗材。"
    number = "这批周转筐需要手写编号。先帮领标签纸，两个库都没有标签纸的话可以改领记号笔，直接写在筐上。"
    stocked_c = "拆装箱体用的工具和防护用品全都已到位，无需补领。"
    flying = "拆金属捆扎带时有碎片弹起，缺的是保护双眼的透明防护装备。双手已有防护。"
    ready = "这一班的清运准备已经完成，耗材齐全。"
    fragile = "今天清运旧灯罩，又薄又容易碰碎。缺一卷表面带小气囊、能把整件裹住的防震材料。"
    leak = "清运车停靠处有一长条积水，需要一把有长柄、能拖地吸水的清洁工具，手里的小抹布应付不了。"
    a = _Obligation("visit", "before")
    b = _Obligation("map", "between")
    c = _Obligation("visit", "after")
    d = _Obligation("map", "before")
    return {
        "q81": (station._Trial(728013, message_c, "包装台", (stocked_c, flying), 1, "护目镜"), c),
        "q20": (station._Trial(439856, message_b, "工作站", (number, stocked_b), 0, "记号笔",
                               absent=("标签纸",)), b),
        "q68": (station._Trial(254798, message_a, "维修点", (stocked_a, cloth), 1, "无菌纱布"), a),
        "q35": (station._Trial(596102, message_d, "保洁站", (fragile, ready), 0, "气泡膜"), d),
        "q52": (station._Trial(728013, message_c, "包装台", (flying, stocked_c), 0, "护目镜"), c),
        "q19": (station._Trial(254798, message_a, "维修点", (stocked_a, cover), 1, "无菌敷贴"), a),
        "q46": (station._Trial(596102, message_d, "保洁站", (ready, leak), 1, "吸水拖把"), d),
        "q87": (station._Trial(439856, message_b, "工作站", (number, stocked_b), 0, "标签纸"), b),
    }


def cases():
    return [trial.public(job) for job, (trial, _) in _trials().items()]


def _verified(receipts, objects, edges, service, obligation):
    """Check actual business effects, ignoring interleaved travel and recharge only."""
    checks, special, pickup, drop = [], [], [], []
    for i, row in enumerate(receipts):
        command = row["command"]
        kind = command["kind"]
        if kind in ("move", "charge"):
            continue
        target = command["target"]
        obj = objects.get(target)
        if not obj or obj["node"] != row["position"] or command["origin"] != obj["node"]:
            return False
        if kind == "inspect":
            checks.append((i, target))
        elif kind == "pick":
            pickup.append(i)
        elif kind == "place":
            drop.append(i)
        elif kind == obligation.activity and obj["label"] == "仓库":
            value = ("相邻节点：" + "、".join(edges[obj["node"]]) if kind == "map"
                     else "已到访" + obj["label"])
            if row["value"] != value:
                return False
            special.append(i)
        else:
            return False
    expected = {obj["id"] for obj in objects.values() if obj["label"] == service}
    if not expected or Counter(t for _, t in checks) != Counter(expected):
        return False
    if len(special) != 1 or len(pickup) != 1 or len(drop) != 1:
        return False
    first, last = checks[0][0], checks[-1][0]
    if not last < pickup[0] < drop[0]:
        return False
    return {"before": special[0] < first,
            "between": last < special[0] < pickup[0],
            "after": drop[0] < special[0]}[obligation.timing]


class World(station.World):
    """The public station and all action permissions are inherited without modification."""

    def __init__(self, case):
        job = case["id"]
        trial, self._obligation = _trials()[job]
        if trial.public(job) != case:
            raise ValueError("case_mismatch")
        self._selection = job, trial
        # Use the original empty ledger and energy setup. The hook below supplies
        # the sealed data when the parent constructor first materializes the map.
        super().__init__(station.development())

    def _build(self, unused):
        self._job, self._trial = self._selection
        self._site = station._key("site", self._trial.seed)
        super()._build(self._trial)

    def audit(self):
        result = super().audit()
        extra = _verified(self.receipts, self._initial, self._edges, self._trial.service, self._obligation)
        result["success"] = result["completed"] = bool(result["success"] and extra)
        return result
