"""SDD-161/166. Parse one complete floor inspection request or one bound amendment.

These proposals confer no authority to move, stop, cancel or sign off a visit.
"""
from __future__ import annotations

import re


LANGUAGE_VERSION = "1.1.0"
_PREFIX = r"(?:请|麻烦)?(?:帮我)?"
_SEP = r"[,;。.]?"
_CATEGORY = re.compile(r"会议室|办公室|实验室|教室|茶水间|资料室|机房|仓库|库房|储藏室|会客室|休息室")
_ROOM = rf"(?:{_CATEGORY.pattern})"
_FLOOR = r"(?:这(?:一)?层(?:楼)?|当前楼层|本楼层|本层)(?:的)?"
_ALL = rf"{_FLOOR}(?:所有|全部|每一?间|每一个|每个)(?:的)?{_ROOM}"
_CHECK = r"(?:检查|巡检|巡查|查看|看|查)(?:一遍|一次|一下)?"
_EACH = r"(?:逐一|逐间|逐个|一间不落地?)"
_TARGET = re.compile(
    rf"{_PREFIX}(?:(?:把|将)?(?:{_ALL}(?:都|{_EACH})?|"
    rf"{_FLOOR}{_ROOM}(?:全?都|全部|{_EACH}))(?:要)?{_CHECK}|"
    rf"{_CHECK}{_ALL}|{_EACH}{_CHECK}{_FLOOR}{_ROOM}){_SEP}"
)

_OCCUPIED = r"(?:屋内|房间里|里面)?有人"
_UNCLEAR = r"(?:看不清(?:楚)?|无法看清|无法看清楚|视线不清)"
_OR = r"或者?"
_RULES = (
    re.compile(
        rf"(?:只|仅|限)(?:能|允许)?(?:在|从)(?:门口|门外)(?:观察|查看|看)"
        rf"(?:{_SEP}(?:不要|不得|禁止|别|不)(?:进去|进入(?:房间)?|入内))?{_SEP}"),
    re.compile(
        rf"(?:如果|若|遇到|发现)?(?:{_OCCUPIED}{_OR}{_UNCLEAR}|{_UNCLEAR}{_OR}{_OCCUPIED})"
        rf"(?:时)?{_SEP}(?:就|则|都|一律)?(?:要)?(?:标记为?|标为|记为|列为)待复核{_SEP}"),
    re.compile(
        rf"(?:如果|若)?(?:电量(?:低|不足|过低)|低电量?)(?:时)?{_SEP}(?:就)?(?:先)?"
        rf"(?:回桩|返桩|回到?充电桩)(?:去)?充电{_SEP}(?:充好电?后?|充完电后?|充电后|之?后)?"
        rf"(?:再)?(?:回来|返回)?(?:接着|继续)(?:查|检查|巡查|巡检|查看){_SEP}"),
)
_FINISH = re.compile(
    rf"(?:最后|(?:检查|查)完后?|巡检结束后){_SEP}(?:回到|返回)(?:出发点|起点)"
    rf"{_SEP}(?:并|再|并向我|向我)?(?:报告|汇报|告诉我)(?:检查|巡查|巡检)?结果[。.!]?"
)

_STATUS = re.compile(
    rf"{_PREFIX}(?:告诉我|说说|查询)?(?:现在|目前)?(?:还剩哪些(?:房间|{_ROOM})|"
    rf"(?:还)?有哪些(?:房间|{_ROOM})没(?:查|检查|巡检)|(?:还剩|还有)(?:多少|几)间没(?:查|检查)|"
    rf"查到哪儿?了|(?:巡检|检查|任务)?进度(?:如何|怎么样了?|到哪了)?)"
    r"[。.?]?"
)
_AREA = rf"(?P<zone>(?:[东西南北中]|[东西][南北]|[A-Z])区)(?:的?{_ROOM})?"
_KEEP = rf"(?:{_SEP}(?:其他|其余)(?:照旧|不变))?[。.!]?"
_EDITS = (
    ("exclude", re.compile(rf"{_PREFIX}{_AREA}(?:先|暂时)?(?:别|不要)(?:去|查|检查|巡检)了?{_KEEP}")),
    ("exclude", re.compile(rf"{_PREFIX}{_AREA}(?:先|暂时)?不(?:查|检查|巡检)了{_KEEP}")),
    ("exclude", re.compile(rf"{_PREFIX}(?:把|将){_AREA}从(?:巡检|检查)(?:里|中)去掉{_KEEP}")),
    ("exclude", re.compile(rf"{_PREFIX}(?:先|暂时)?(?:跳过|略过|排除|不去){_AREA}{_KEEP}")),
    ("include", re.compile(rf"{_PREFIX}(?:恢复(?:检查|巡检)?|重新纳入|加回){_AREA}{_KEEP}")),
    ("include", re.compile(rf"{_PREFIX}(?:把|将)?{_AREA}(?:也要查|恢复检查|恢复巡检|加回来|重新加进来){_KEEP}")),
    ("prioritize", re.compile(rf"{_PREFIX}(?:优先|先)(?:检查|查|巡检|巡查){_AREA}{_KEEP}")),
    ("prioritize", re.compile(rf"{_PREFIX}{_AREA}优先(?:检查|巡检)?{_KEEP}")),
)


def _text(text: str) -> str:
    if type(text) is not str or not 1 <= len(text) <= 512 or not text.isprintable():
        raise ValueError("请输入 1 至 512 个可显示的字符。")
    return text.translate(str.maketrans("，；！？", ",;!?", " "))


def parse_order(text: str) -> dict:
    """Require scope, category, explicit coverage, all three rules and a final report."""
    value = _text(text)
    target = _TARGET.match(value)
    if not target:
        raise ValueError("请明确检查当前楼层的哪一类房间，并说明是否全部检查。")
    pos = target.end()
    # Independent rules may be given in any order. Consume each exactly once.
    remaining = list(_RULES)
    while remaining:
        for rule in remaining:
            match = rule.match(value, pos)
            if match:
                pos = match.end()
                remaining.remove(rule)
                break
        else:
            raise ValueError("请明确只在门口观察、有人或看不清待复核，以及低电回桩充电后续查。")
    if not _FINISH.fullmatch(value, pos):
        raise ValueError("只支持最后返回出发点并报告检查结果，请核对未识别的要求。")
    return dict(category=_CATEGORY.search(target.group()).group(), scope="current_floor",
                quantifier="all", doorway_only=True, review_if=["occupied", "unclear"],
                recharge_and_resume=True, return_to_start=True, report=True)


def parse_edit(text: str, *, category: str | None = None) -> dict:
    """Pass the admitted order's category before applying an edit to the pending work."""
    value = _text(text)
    if category is not None and (type(category) is not str or not _CATEGORY.fullmatch(category)):
        raise ValueError("原单房间类别无效。")
    explicit = _CATEGORY.search(value)
    if explicit and category is not None and explicit.group() != category:
        raise ValueError("房间类别与原单不符，请核对后再修改。")
    if _STATUS.fullmatch(value):
        proposal = {"kind": "status"}
    else:
        for kind, rule in _EDITS:
            match = rule.fullmatch(value)
            if match:
                proposal = {"kind": kind, "zone": match["zone"]}
                break
        else:
            raise ValueError("请查询进度，或仅指定一个区域进行跳过、恢复或优先检查。")
    if explicit:
        proposal["category"] = explicit.group()
    return proposal
