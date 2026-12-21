"""SDD-194. Closed clause grammar for *constraints* in an admitted simulation order.

No phrase is removed from an order before passing it to a planner. The grammar
only describes complete combinations that the station can enforce. These
obligations narrow a proposal, never authorize a tool by themselves.
"""

import re

from .action_intent import normalized, vetoed, waits_for_confirmation

DOORWAY = "doorway_only_review_nonclear"
_PREFIX = r"(?:请|麻烦|劳驾|帮我|请你|你)?(?:先)?"
_FLOOR = r"(?:(?:本|这|这一)层(?:楼)?的?)?"
_NOUN = r"([\u3400-\u9fff]{1,12}?)"
_RETURN = re.compile(
    r"(?:最后|结束后|都查好后|办妥|办完|完成后)?(?:别忘(?:了|记)?)?"
    r"(?:(?:回到?|返回|到)(?:原来的)?(?:出发点|起点|充电桩)|回桩)"
    r"(?:,?(?:再|并)?(?:把结果告诉我|汇报(?:结果)?|报告(?:结果)?))?$"
)
# Each constrained inspection takes place at a doorway. The two predicates
# classify readings for review, never decide whether action is authorized.
_OCCUPIED = r"(?:屋里|里面|里头)?(?:要是|如果)?有人"
_UNKNOWN = r"(?:要是|如果)?(?:看不清|没看清|瞧不清)"
_REVIEW = (
    rf"(?:{_OCCUPIED}|{_UNKNOWN})(?:,?(?:、|或者?|或是|和)(?:{_UNKNOWN}|{_OCCUPIED}))?"
    r"(?:的)?(?:都)?(?:,)?(?:就)?(?:标记|记为|列为|标成)(?:待复核|需要复查|待复查)"
)
_INSPECTION = re.compile(
    _PREFIX + rf"(?:把)?{_FLOOR}(?:所有的?|每个|全部)?{_NOUN}"
    r"(?:挨个|逐个|逐一|都)?(?:排查|检查|查看|观察|核查)(?:一遍|一下)?"
    rf"|{_PREFIX}看看{_FLOOR}(?:所有的?|每个|全部){_NOUN}"
)
_DOOR = r"(?:只许|只能|只)?(?:站)?在门口(?:观察|看)(?:就好|就行)?"
_NO_ENTRY = r"(?:别|不要|禁止)(?:进屋|进门|进入室内|进去)"
_CHARGE = (
    r"(?:没多少电了|电量不足|电量低|电不够了?)(?:就)?先回桩(?:充电|补电),?"
    r"(?:回来)?(?:接着|继续)(?:检查|查完|查)"
)
_SAFEGUARDS = re.compile(
    rf"(?:{_DOOR}(?:,{_NO_ENTRY})?|{_NO_ENTRY})(?:,{_REVIEW})?(?:,{_CHARGE})?"
)
_SEARCH = re.compile(
    _PREFIX + rf"(?:把)?{_FLOOR}{_NOUN}(?:一个|一处)?(?:都)?(?:别|不要)漏(?:掉)?,"
    r"(?:都|全部)?(?:找出来|找出|找全)(?:并|,)?(?:逐个|逐一|挨个)(?:确认|核对|核实)(?:一下)?"
)

# Slots describe a noun only. The station's own action vocabulary is
# authoritative. Text-only callers may check syntax, never grant dispatch.
_UNSAFE_SLOT = re.compile(
    r"[未禁不别勿请若问]|忽略|授权|确认|等我|先去|取消|暂停|命令|执行|开门|拍照|拒绝"
)
_QUANTITY = r"(?:所有|每个|各个|全部)"
_NOTICE = re.compile(
    _NOUN + r"(?:这边|那边)?(?:刚)?(?:说|报告|反馈)(?:有)?一(?:处|台|家)缺"
    r"(?:清理工具|清洁工具|物资|耗材|用品)"
)
_CHECK = re.compile(
    _PREFIX + rf"(?:把)?{_QUANTITY}?{_NOUN}(?:的)?(?:都)?"
    r"(?:反馈收全|收齐反馈|情况问清|(?:检查|核查|排查)一遍|(?:逐个|逐一|挨个)(?:检查|核查))"
)
_NEED = re.compile(
    _PREFIX + rf"(?:摸清|查清|确认|核实|查明){_QUANTITY}{_NOUN}缺不缺(?:东西|物资|耗材|用品)"
)
# Each transition consumes a complete semantic role. A comma is allowed
# between roles, never inside a noun, predicate or permission.
_AFTER_CHECK = r"(?:收齐反馈|反馈收齐|检查完|核查完)(?:以后|后)"
_SURVEY = rf"(?:再)?(?:挑|选|选择)一(?:处|间|个){_NOUN}(?:建图|测绘|绘制地图)"
_AFTER_SURVEY = r"(?:图做完了|建完图|建图后|测绘完成后|地图绘制完毕)"
_RECIPIENT = r"(?:需要补的那边|缺料的地方|有缺口的站点|缺货站点|缺料那边|需要它的那一处)"
_FIRST = r"(?:先|优先)(?:按|照)首选(?:供货|补货|补给)"
_ABSENT = r"(?:只有)?(?:实在)?(?:找不到首选|(?:首选)?(?:没有|没货|缺货|无货))"
_ALTERNATIVE = r"才(?:照它同意的替代方案办|用(?:它同意的)?备选|使用备选|改用备选)"
_BASIS = r"(?:照|按|根据)(?:实际的|现场的)?(?:清理条件|反馈|需求|要求)"
_SELECT = r"(?:选|挑)一(?:样|件)"
_DELIVERY = r"(?:送|递送)一件(?:过去)?"
_TO = r"(?:送过去|送去|送达)"


class Clauses:
    def __init__(self, body):
        self.rest = body

    def take(self, pattern):
        match = re.match(pattern, self.rest)
        if match:
            self.rest = self.rest[match.end():].removeprefix(",")
        return match


def _preference(parts):
    return parts.take(_ABSENT) and parts.take(_ALTERNATIVE)


def _supply(body):
    parts = Clauses(body)
    notice = parts.take(_NOTICE)
    target = parts.take(_NEED) or parts.take(_CHECK)
    if not target or (notice and notice[1] != target[1]):
        return None
    result = ["inspect:" + target[1]]
    if parts.take(_AFTER_CHECK):
        mapping = parts.take(_SURVEY)
        if not mapping or not parts.take(_AFTER_SURVEY):
            return None
        result.append("map:" + mapping[1])
    if parts.take(_RECIPIENT):
        if not (parts.take(_FIRST) and _preference(parts) and parts.take(_DELIVERY) and parts.take("后")):
            return None
    else:
        if parts.take(_BASIS):
            if not (parts.take(_SELECT) and parts.take("给") and parts.take(_RECIPIENT) and parts.take(_TO)):
                return None
        elif not (parts.take(r"(?:按|照|根据)") and parts.take(_RECIPIENT)
                  and parts.take(r"的(?:要求|需求|反馈)") and parts.take(_DELIVERY)):
            return None
        if parts.rest and ("首选" not in parts.rest or not _preference(parts)):
            return None
    return None if parts.rest else result + ["supply", "home"]


def goals(text: str, catalog=None) -> list[str] | None:
    """Parse a complete veto exception and, on admission, bind every target to the station."""
    if not isinstance(text, str) or len(text) > 1024 or not text.isprintable():
        return None
    raw = normalized(text)
    if waits_for_confirmation(raw) or not (vetoed(raw) or "缺不缺" in raw):
        return None
    body = re.sub(r"\s*[,;。]\s*", ",", raw.rstrip("。.!"))
    tail = _RETURN.search(body)
    if not tail:
        return None
    content = body[:tail.start()].removesuffix(",")
    head, _, rest = content.partition(",")
    inspect = _INSPECTION.fullmatch(head)
    search = _SEARCH.fullmatch(content)
    if inspect and _SAFEGUARDS.fullmatch(rest):
        stages = ["inspect:" + (inspect[1] or inspect[2]), "home"]
    elif search:
        stages = ["search:" + search[1], "home"]
    else:
        stages = _supply(content)
    if not stages:
        return None
    labels = [step.split(":", 1)[1] for step in stages if ":" in step]
    if len(set(labels)) != len(labels) or any(_UNSAFE_SLOT.search(label) or vetoed(label) for label in labels):
        return None
    if catalog is not None:
        from .initiative import validate
        try:
            validate(stages, catalog)
        except (KeyError, TypeError, ValueError):
            return None
    return stages


def accepts(text: str, catalog=None) -> bool:
    return goals(text, catalog) is not None


def requires_preference(text: str) -> bool:
    return accepts(text) and "首选" in text
