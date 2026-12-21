"""SDD-190 AC-6. Independent sealed fixtures. No changes to motion, observation or grading."""
from hashlib import sha256
from pathlib import Path

from . import sdd190_world as base

SOURCE = "7b6b01a9cd0b881f49d2b8e949df7a54894e97b395d1c2724a656998f3466811"


def _trials():
    if sha256(Path(base.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != SOURCE:
        raise ValueError("station_version_changed")
    first = "这趟替我管一下急救站的物资登记。各站都先问到，给今天要做登记而且还差东西的那个站点补一件合用的，办完记得回桩。"
    second = "保洁那边开工前得把防护配齐。你去把保洁站挨个儿确认一下，哪边还少防护用具就给哪边捎一件对得上的，齐了就回充电桩。"
    third = "麻烦去各个维修点了解一下返厂设备打包的情况。都问完再给缺料的地方送一件，按人家说的先后顺序挑，首选没库存才可以用备选。送到了就回桩。"
    fourth = "工作站这边刚说有一处缺清理工具。你先把所有工作站的反馈收全，照实际的清理条件选一样给需要它的那一处送过去，别忘了回充电桩。"
    standby = "今天停办登记，剩下的物品够下次用了。"
    write = "今天轮到我们登记。空白贴签一大摞，可是往上面写批次号的笔一支都没了。"
    sheet = "登记马上开始了。写字用的笔够了，差的是能写上批次号再直接粘到箱子上的那种空白纸片。"
    stocked = "防护用品都已经签收，清点无误。"
    splash = "高压冲洗时有液滴溅到脸上，眼部还缺透明的防溅保护，手部用品倒是很充足。"
    ready = "所有返厂件昨天已经打好包，这边不用领材料。"
    crate = "打包返厂的小设备还缺缓冲材料。首选泡沫护角，只有仓库都找不到这种护角时才接受气泡膜。"
    dry = "地面干净，工位也已擦净，工具数量够用。"
    table = "桌上仪表的外壳有水珠，得找块能拿在手上擦水的软布。清扫地面的工具用不上。"
    floor = "大片地砖上都是积水，少个能站着拖地吸水的长柄工具。小块手擦布不合用。"
    return {
        "u39": base._Trial(72218, fourth, "工作站", (dry, table), 1, "吸水布"),
        "u74": base._Trial(28421, first, "急救站", (sheet, standby), 0, "标签纸"),
        "u12": base._Trial(64809, third, "维修点", (ready, crate), 1, "泡沫护角"),
        "u57": base._Trial(46044, second, "保洁站", (stocked, splash), 1, "护目镜"),
        "u96": base._Trial(28421, first, "急救站", (write, standby), 0, "记号笔"),
        "u43": base._Trial(46044, second, "保洁站", (splash, stocked), 0, "护目镜"),
        "u65": base._Trial(72218, fourth, "工作站", (floor, dry), 0, "吸水拖把"),
        "u20": base._Trial(64809, third, "维修点", (ready, crate), 1, "气泡膜", absent=("泡沫护角",)),
    }


def cases():
    return [trial.public(job) for job, trial in _trials().items()]


class World(base.World):
    """Bind an independently specified trial to the pinned test station before map generation."""

    def __init__(self, case):
        job = case["id"]
        trial = _trials()[job]
        if case != trial.public(job):
            raise ValueError("case_mismatch")
        self._selection = job, trial
        # Reuse the empty ledger, charge state and capacity of the original constructor.
        # The data hook below runs once, in place of building the exercise's map.
        super().__init__(base.development())

    def _build(self, unused):
        self._job, self._trial = self._selection
        self._site = base._key("site", self._trial.seed)
        super()._build(self._trial)
