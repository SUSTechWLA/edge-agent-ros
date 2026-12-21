"""SDD-151/160/166. Bind complete clauses before planning any motion."""
import re

if __package__:
    from . import skill_workflows
    from .planning_intents import GNSS_SPAN_RE, STATUS_QUERY, geographic_status_requested, normalized, spoken_status
else:
    import skill_workflows
    from planning_intents import GNSS_SPAN_RE, STATUS_QUERY, geographic_status_requested, normalized, spoken_status

from edge_contracts import action_intent
from edge_contracts.errors import Refused, failure
from edge_contracts.skill_workflow import match_direct_skill

PROVIDER = "local/composite@1.0.0"
_NAV = re.compile(
    r"^(?:(?:请你|请|麻烦|帮我|带我|我要|我想|先|依次|把车|从[^,。;]{1,32}出发,?)\s*){0,4}"
    r"(?:前往|去|到|返回|回到|导航到|开到|开去|走到|驶向|驶到|移动到|巡航|巡访|巡视|巡查|巡检|靠近|找个|找一个)"
    r"|^(?:please\s+)?(?:go\s+to|navigate\s+to|drive\s+to|move\s+to|visit|head\s+to|inspect)\s+",
    re.I,
)
_ORDER = re.compile(
    r"(?:[,;。]\s*)?(?:(?:到了|到达)(?:以后|之后|后)|然后(?:再)?|之后|接着|随后|最后|顺便|"
    r"并且|再(?=前往|去|到|回|导航|开|扫描|探索|建图|为|对|汇报|报告|查询|等)|\b(?:and\s+)?then\b)\s*"
    r"|[,;。]\s*(?=(?:请你?|麻烦|帮我)?(?:自主)?(?:扫描|探索|测绘|为|对|把|开灯|开门|关|打开|等|报告|汇报|查询|查看))"
    r"|(?:[,;。]\s*)?并(?=请|帮我|打开|关闭|开|关|停|等待|执行|查看|报告|汇报|查询|返回|前往|去)",
    re.I,
)
_MAP = re.compile(r"建图|(?:建立|构建|生成|扫描)好?(?:语义)?地图")
_LIMIT = re.compile(
    r"如果|除非|若|否则|要是|不要|别去|先别|禁止|不得|等(?:待|候)?\s*(?:我|几|一下|一会|半|[零一二两三四五六七八九十百\d]+)\s*"
    r"(?:秒|分钟|分|小时|天)?|\b(?:unless|if|wait)\b",
    re.I,
)
_UNBOUND = re.compile(
    r"那里|这里|那边|这边|刚才|上次|同一|任意|随便|还是|或|合适的|并|(?<=\w)[和与及](?=\w)|"
    r"^(?:和|再|来|的|过去|那儿|这儿|某地|[那这某](?:个|片|一片)?(?:地方|区域|地点|位置))$"
)
_SIMPLE_NAME = re.compile(r"\w[\w -]{0,79}")


def _clarify(detail):
    raise failure(Refused, detail + "，未派发任何步骤。", "planner.composite_clarify", "planner")


def _ready(caps, tool, effect, params):
    cap = caps.get(tool)
    if (not cap or cap.get("id") != tool or cap.get("effect") != effect or cap.get("parameters") != params
            or cap.get("draining") or cap.get("status") in ("draining", "offline", "unavailable")):
        _clarify("组合任务所需工具缺失、已停接或契约改变")


def _direct(clause, caps, skills, tool, slot):
    """Resolve exactly one full direct workflow against the same immutable snapshot."""
    _ready(caps, tool, "idempotent", {slot: "string"})
    if not skills:
        _clarify("未启用完整的组合技能")
    choices = [m for s in skills.direct
               if (m := match_direct_skill(clause, caps, [s], fullmatch_only=True))]
    if (len(choices) != 1 or skills.lookup(choices[0]["skill"]["id"]) is None
            or skill_workflows.match_family_request(clause, caps, skills)):
        _clarify("请分别说明导航地点和具名建图范围")
    match = choices[0]
    step, = match["steps"]
    target = step["args"].get(slot)
    if (step["tool"] != tool or not isinstance(target, str) or target == clause or target not in clause
            or not _SIMPLE_NAME.fullmatch(target)
            or _UNBOUND.search(target) or _MAP.search(target)):
        _clarify("请使用明确的地点和单一建图范围")
    return match


# SDD-160 AC-1. Accept only complete, bounded clauses, without inventing parameters.
SPOKEN_PROVIDER = "local/composite@1.1.0"
PARTIAL_PROVIDER = "local/composite@1.2.0"
_NAV_TOOL = "navigate_survey_place"
_MAP_TOOL = "survey_area"
_SPOKEN_ORDER = re.compile(
    r"(?:[,;。]\s*)?(?:然后再?|接下来|接着|之后|随后|最后|完事儿?|收尾时|(?P<arrival>到那儿再|到了以后|到达后)|"
    r"再(?=出发|前往|去|到|开到|走到|导航|回|为|给|把|扫描|探索|报告|查询|汇报)|"
    r"(?<=\w)后(?=把|为|给|扫描|探索))\s*|[,;。]\s*"
)
_PREFIX = re.compile(r"^(?:(?:请你|请|麻烦你|麻烦|帮我|带我|先)\s*){0,3}")
_TRAVEL = re.compile(
    r"(?:出发)?(?:跑一趟|跑趟|赶到|前往|导航到|开到|回到|返回|走到|去|到)\s*(?P<place>\w[\w -]{0,79})"
)
_TRIP = re.compile(r"(?P<place>\w[\w -]{0,79}?)(?:先)?(?:走|跑)一趟")
_DESTINATION = re.compile(r"(?:目的地|终点)(?:就)?(?:定在|设为|是)(?P<place>\w[\w -]{0,79})[,;]\s*(?:出发|走)吧?")
_AREA = r"(?P<area>\w[\w -]{0,39}?)"
_SURVEY_FORMS = tuple(re.compile(expr) for expr in (
    r"(?:把|将)?" + _AREA + r"的(?:地图|图)(?:先)?(?:扫出来|建起来|建好|画出来)",
    _AREA + r"(?:这片|这块)(?:给我|帮我)?(?:画|建)(?:一)?张地图",
    r"(?:为|给|对)" + _AREA + r"(?:自主)?(?:建好图|建图|建一?张(?:地图|图))",
    r"(?:把|将)" + _AREA + r"(?:测绘成图|绘制成地图)",
    r"(?:自主)?(?:扫描|探索)" + _AREA + r"(?:并)?(?:建图|建立地图|生成地图)",
))
_EXTRA = re.compile(
    r"再将|再帮|递给|交给|送给|拿给|打开|关闭|关门|开门|开灯|关灯|"
    r"打个转|转一圈后|拍照|等我|等待|请勿|切勿|不能|不许|无须|不用|不必|确认后|"
    r"不经过|不得|再等|另外|同时|顺便|取走|拿走|带走|递交|拿来|取来|带来|放到|放在|取快递|送快递|"
    r"不进|不去|别进|别走|别动|只在|只到|禁止|避开|绕开|前把|(?<![最然之达以])后去|注意|(?:若|如)有|或(?=\w)"
)
_AMBIGUOUS = re.compile(
    r"那个|这个|那儿|这儿|同上|原地|刚刚|都去|其中|随意|哪个|上一|每个|所有|全部|"
    r"然后|接着|再|之后|随后|最后|之前|以前|并|要是|别|不要|经过|到达后|出发|"
    r"建图|地图|扫描|探索|报告|汇报|查询|经纬度|GPS|状态|转圈|先去|前往|导航到|"
    r"不去|不进|绕开|绕过|避开|仅限|分钟|小时|秒钟|(?:那里|这里|那边|这边)", re.I
)
_MAP_FIRST = re.compile(r"^(?:为|对|给|把|将|扫描|探索|自主扫描|自主探索).*(?:建图|地图|建好图|扫出来|成图)")
_MAP_ALIAS = re.compile(r"建张图|建一张图|建好图|图扫出来|图先?建起来|测绘成图|画一?张地图")


def _clause(text):
    """Return tool, original slot, and whether this phrase needs the extension."""
    value = _PREFIX.sub("", text.strip())
    if STATUS_QUERY.fullmatch(value):
        return "status", value, False
    if spoken_status(value):
        return "status", value, True
    for pattern in _SURVEY_FORMS:
        m = pattern.fullmatch(value)
        if m:
            return _MAP_TOOL, m["area"], not _MAP.search(value) or value.startswith("给")
    trip = _TRIP.fullmatch(value) or _DESTINATION.fullmatch(value)
    if trip:
        return _NAV_TOOL, trip["place"], True
    move = _TRAVEL.fullmatch(value)
    if move:
        return _NAV_TOOL, move["place"], not _NAV.match(text) or value.startswith("出发")
    return None


_RELATION = {"导航": _NAV_TOOL, "建图": _MAP_TOOL, "汇报": "status"}
_PARTIAL = re.compile(r"顺序不限|(?:导航|建图|汇报)先于|(?:前|后)两项(?:顺序|次序)")
_GUARD_PARTIAL = re.compile(
    r"同时|并行|条件|待定|等我|确认|先后|顺序|不能|要求|仅限|之后|先|最后|"
    r"只|暂停|停止|停下|停车|跳过|返回后|进去|绕过|停留|改成|取消|拍摄|运送|搬运|送到|递送"
)


def _partial(request, caps, skills, trace):
    """Compile explicit precedence into one serial plan with stable mention-order ties.

    No concurrent execution or skipped verification is implied by an absent edge.
    Each of the three distinct actions must be present and bind in full.
    """
    if not _PARTIAL.search(request):
        return None
    if len(request) > 512 or _LIMIT.search(request) or _EXTRA.search(request):
        _clarify("请确认各项要求和先后次序")
    chunks = re.split(r"\s*[,;。]\s*", request)
    relation = None
    if len(chunks) == 3 and chunks[1] == "前两项顺序不限" and chunks[2].startswith("最后"):
        parts = [*re.split("[和、]", chunks[0]), chunks[2][2:]]
        edges = [(0, 2), (1, 2)]
    elif (len(chunks) == 3 and chunks[2] == "后两项顺序不限" and chunks[0].startswith("先")
          and chunks[1].startswith("然后")):
        parts = [chunks[0][1:], *re.split("[和、]", chunks[1][2:])]
        edges = [(0, 1), (0, 2)]
    elif len(chunks) == 2:
        parts = chunks[0].split("、")
        edges = []
        relation = re.fullmatch(r"只要求(导航|建图|汇报)先于(导航|建图|汇报)", chunks[1])
        if not relation and chunks[1] != "三项顺序不限":
            _clarify("请明确三项动作的先后约束")
    else:
        _clarify("请逐项列明动作及其先后约束")
    if len(parts) != 3 or any(_GUARD_PARTIAL.search(p) for p in parts):
        _clarify("不能丢弃额外条件或冲突次序")
    actions = [_clause(p) for p in parts]
    if not all(actions) or {a[0] for a in actions} != set(_RELATION.values()):
        _clarify("需要一次具名导航、一次区域建图和一次汇报")
    if relation:
        names = [a[0] for a in actions]
        edges = [tuple(names.index(_RELATION[x]) for x in relation.groups())]
    ordered = []
    while len(ordered) < len(actions):
        ready = next((i for i in range(len(actions)) if i not in ordered
                      and all(a in ordered for a, b in edges if b == i)), None)
        if ready is None:
            _clarify("动作之间存在循环依赖")
        ordered.append(ready)
    return _bind_actions([actions[i] for i in ordered], request, caps, skills, trace, PARTIAL_PROVIDER)


def _spoken(request, caps, skills, trace):
    if len(request) > 512 or not (_NAV_TOOL in caps or _MAP_TOOL in caps or "status" in caps):
        return None
    initial = _PREFIX.sub("", request)
    destination = _DESTINATION.fullmatch(initial)
    # Bracketed geographic coordinates belong to a single navigation argument.
    protected = [m.span() for m in GNSS_SPAN_RE.finditer(request)]
    boundaries = [] if destination else [m for m in _SPOKEN_ORDER.finditer(request)
                                         if not any(a <= m.start() < b for a, b in protected)]
    parts = []
    start = 0
    for boundary in boundaries:
        parts.append(request[start:boundary.start()].strip())
        start = boundary.end()
    parts.append(request[start:].strip())
    actions = [_clause(p) for p in parts]
    first = actions[0]
    nav = _NAV.match(request)
    survey_first = _MAP_FIRST.match(initial)
    for index, boundary in enumerate(boundaries):
        if not boundary["arrival"]:
            continue
        prior = actions[index]
        # A comma may be inside a geographic target or a legacy multiple-stop route.
        if not (prior and prior[0] == _NAV_TOOL or _NAV.match(parts[index])
                or nav and re.match(r"(?:东经|西经|北纬|南纬|回)", parts[index])):
            _clarify("到达后的要求需要前一项明确的导航动作")
    # A greedy navigation slot must not turn a delivery, wait or veto into a destination.
    if _NAV_TOOL in caps or _MAP_TOOL in caps:
        affects_motion = nav or survey_first or (first and any(a and a[0] != "status" for a in actions))
        if affects_motion and (_LIMIT.search(request) or _EXTRA.search(request)):
            _clarify("请明确条件、禁行要求或后续动作")
        if re.match(r"(?:请|麻烦)?(?:不要去|别去|不要前往|禁止前往|不要移动到)", request):
            raise failure(Refused, "指令要求禁止或不要移动，未派发运动", "planner.negated_motion", "planner")
        if re.match(r"别|不得|不要|禁止|除非|如果|若|要是", initial) and re.search(
                r"去|前往|导航|建图|扫描|探索|走一趟|跑一趟|测绘成图|图扫出来|建张图", request):
            _clarify("尚未获得明确的执行要求")
    kinds = [a[0] if a else None for a in actions]
    # Keep SDD-151's original path and provider identity for its existing order.
    new_order = (_MAP_TOOL in kinds and "status" in kinds
                 and kinds != [_NAV_TOOL, _MAP_TOOL, "status"])
    # "自主扫描一遍，建立好语义地图" is already one complete direct skill.
    map_result = len(parts) == 2 and re.fullmatch(r"并?(?:建立|构建|生成)好?(?:语义)?地图", parts[1])
    survey_then = len(parts) > 1 and (kinds[0] == _MAP_TOOL or survey_first and not map_result)
    extended = (any(a and a[2] for a in actions) or new_order or survey_then
                or nav and (_MAP_ALIAS.search(request) or re.search(r"(?:再|后)(?:把|给)", request)))
    if not extended:
        return None
    if not all(actions) or len(parts) > 3 or len({a[0] for a in actions}) != len(actions):
        _clarify("无法逐项确认动作或顺序")
    if any(a[0] != "status" for a in actions) and not (_NAV_TOOL in caps or _MAP_TOOL in caps):
        return None
    return _bind_actions(actions, request, caps, skills, trace, SPOKEN_PROVIDER)


def _bind_actions(actions, request, caps, skills, trace, provider):
    steps, sources, choices = [], {}, []
    for tool, target, _ in actions:
        if tool == "status":
            _ready(caps, "status", "read", {})
            step = {"tool": "status", "args": {}}
            if geographic_status_requested(target):
                step["status_frame"] = "WGS84"
            steps.append(step)
            continue
        if not _SIMPLE_NAME.fullmatch(target) or _UNBOUND.search(target) or _AMBIGUOUS.search(target):
            _clarify("请使用单一、明确的地点或建图范围")
        slot, clause = (("place", "前往" + target) if tool == _NAV_TOOL
                        else ("area", "扫描" + target + "并建图"))
        choice = _direct(clause, caps, skills, tool, slot)
        if choice["steps"][0]["args"][slot] != target or target not in request:
            _clarify("技能绑定改变了用户指定的地点或范围")
        choices.append(choice)
        sources[len(steps)] = choice["skill"]
        steps.extend(choice["steps"])
    for choice in choices:
        skill_workflows.trace_direct_match(choice, trace)
    return steps, sources, provider


def resolve(text, caps, skills, trace, local_plan):
    """Return ordered proposals or defer intact legacy single-action requests."""
    request = normalized(text)
    if (_NAV_TOOL in caps or _MAP_TOOL in caps) and action_intent.unbound_custody(
            action_intent.normalized(text)) and (_NAV.match(request) or _MAP.search(request)):
        _clarify("存在取送或持物要求，当前导航或建图步骤无法核验这些动作")
    partial = _partial(request, caps, skills, trace)
    if partial is not None:
        return partial
    spoken = _spoken(request, caps, skills, trace)
    if spoken is not None:
        return spoken
    if not _NAV.match(request) or ("navigate_survey_place" not in caps and not _MAP.search(request)):
        return None
    if _LIMIT.search(request):
        _clarify("请明确条件、等待、禁行要求及执行时机")
    clauses = [s.strip() for s in _ORDER.split(request)]
    if not _MAP.search(request):
        # Existing tours and status reports have their own parameter grammar.
        # Reject an unidentified *action* following an explicit sequencing word.
        for index, part in enumerate(clauses[1:], 1):
            if _NAV.match(part) or re.match(r"回(?!来).+", part):
                continue
            if (index != len(clauses) - 1 or not (STATUS_QUERY.fullmatch(part) or
                    re.fullmatch(r"(?:请|帮我)?(?:查看)?(?:报告|查询|查看|汇报)(?:一下)?(?:当前|现场|区域|传感器)?"
                                 r"(?:状态|位姿|位置)(?:与障碍)?", part))):
                _clarify("无法确认后续动作，请分别说明各步要求")
            # An explicit report must survive the original route grammar. A
            # navigation-only template cannot stand in for both actions.
            _ready(caps, "status", "read", {})
            steps = local_plan(request, caps)
            if (not steps or len(steps) != 2 or steps[0]["tool"] not in ("navigate_survey_place", "inspect")
                    or steps[1]["tool"] != "status"):
                _clarify("请明确到达后的汇报要求")
            return steps, {}, "local"
        return None
    if len(clauses) not in (2, 3) or not _MAP.search(clauses[1]):
        _clarify("导航后建图需要另行指定建图范围")
    if len(clauses) == 3:
        if (not STATUS_QUERY.fullmatch(clauses[2]) or
                geographic_status_requested(clauses[2]) and not geographic_status_requested(request)):
            _clarify("无法确认建图后的要求")
        _ready(caps, "status", "read", {})
    nav = _direct(clauses[0], caps, skills, "navigate_survey_place", "place")
    survey = _direct(clauses[1], caps, skills, "survey_area", "area")
    steps = []
    sources = {}
    for choice in (nav, survey):
        skill_workflows.trace_direct_match(choice, trace)
        sources[len(steps)] = choice["skill"]
        steps.extend(choice["steps"])
    if len(clauses) == 3:
        steps.append({"tool": "status", "args": {}})
    return steps, sources, PROVIDER
