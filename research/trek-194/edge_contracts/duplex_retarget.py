"""SDD-149/154/160 · deterministic dialogue for an owner-admitted staged patrol.

The caller supplies a fresh Journal snapshot and an independently pinned site
directory. A proposed revision carries no execution, cancellation or stop rights.
Commit under the same lock as stage advancement and operation dispatch.
"""
from __future__ import annotations

import re
import unicodedata

from edge_contracts.errors import Refused, failure
from edge_contracts.skill_catalog import validate_catalog


VERSION = "1.3.0"
NAVIGATION = "navigate_survey_place"
_FIELDS = {"id", "trace_id", "request_id", "text", "revision", "active"}
_NAME = re.compile(r"[\u3400-\u9fffA-Za-z0-9][\u3400-\u9fffA-Za-z0-9_·()-]{0,63}")
_PATROL = re.compile(r"(?:请|麻烦)?(?:帮我)?(?:依次|按顺序)?(?:巡检|巡访|巡查) *(.+)")
_CONSTRAINED = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:巡检|巡访|巡查)这些(?:站点|巡检点)[:：] *([^。；;]+)[。；;] *(.+)")
_INSERT_AT = re.compile(
    r"在(?P<anchor>[^，,、]{1,64}?)(?P<side>之前|之后)(?:加一站|插入)(?P<place>[^，,、]{1,64})")
_MOVE_TO = re.compile(
    r"(?:把|将)(?P<place>[^，,、]{1,64}?)移到(?P<anchor>[^，,、]{1,64})(?P<side>之前|之后)")
_REMOVE = re.compile(r"取消(?P<place>[^，,、]{1,64})这一站")
_FIRST = re.compile(r"(?:请|麻烦)?(?:帮我)?先(?:前往|去|到) *(.+)")
_FOLLOWING = re.compile(r"(再|然后|接着|最后)(?:前往|去|到) *(.+)")
_WHERE = r"(?:咱们|我们|机器人)?(?:现在|目前)?(?:走)?到哪(?:儿|里)?了"
_REMAINING = r"(?:后面|接下来)?(?:还得跑|还要去|还剩)(?:哪几个|哪些)(?:地方|站点|巡检点)"
_QUERY = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:查看|查询|报告|汇报|说说|告诉我|看看)?(?:一下)?"
    r"(?:现在|当前|目前)?(?:的)?(?:任务|巡检|建图|扫描)?"
    r"(?:进度(?:如何|怎么样|是多少|到哪了)?|状态(?:如何|怎么样)?|到哪了|到哪里了|"
    r"走到哪了|扫到哪了|还剩哪些(?:巡检点|站点)|还剩几站|下一站是哪里|下一站去哪)"
    r"[?？]?|"
    rf"(?:{_WHERE}(?:[，,？?] *{_REMAINING})?|{_REMAINING})[?？]?"
)
_NAMED_NEXT = re.compile(
    r"(?P<old>[^,，、]{1,64}?)(?:先)?别去了?[，,] *(?:改去|换成|改成) *(?P<new>[^,，、]{1,64})"
    r"(?:[，,] *(?P<keep>其他|其余|最后一站)照旧)?"
)
_BETWEEN = re.compile(
    r"过了(?P<current>[^,，、]{1,64})直接去(?P<new>[^,，、]{1,64})[，,] *(?P<last>[^,，、]{1,64})留在最后"
)
_STOP = re.compile(
    r"(?:(?:(?:前面|前方|后面|后方|路上|旁边)?(?:有(?:人|小孩|行人|障碍物?|车|危险)|危险|小心|注意|快撞上了?))[,!。; ]*)?"
    r"(?:请你?|麻烦)?(?:先|现在|马上|立即|立刻|紧急|赶紧|快|迅速){0,2}"
    r"(?:停一下|停一停|停下来?|停车|停住|停止行驶|停止移动|停止运动|暂停一下|急停|刹车|停)"
    r"(?:[!,。;].*|(?:别|不要|等我|然后|再去|改去).*)?"
    r"|(?:please\s+)?(?:emergency\s+)?stop(?:\s+(?:now|immediately|the robot))?[!.]*", re.I
)
STOP_DETAIL = ("已识别停车诉求。本次对话未发出停车指令，未确认停稳，未改线。"
               "请立即联系原运动控制方停车并独立核验停稳，重新授权后才能改派。紧急情况请使用现场急停。")
_CHANGE = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:把|将)?"
    r"(?:(?P<next>下一站|下个巡检点|下一个巡检点)(?:改为|改成|换成|改去)|"
    r"(?P<insert>在下一站前插入|插入下一站)|"
    r"(?P<append>追加巡检|追加站点|末尾增加)|"
    r"(?P<replace>后续路线|后续巡检路线|剩余路线|剩余巡检点)(?:改为|改成|换成)|"
    r"(?P<current>(?:当前目标|当前站点|当前目的地)(?:改为|改成|换成)|现在改去|立即改去)) *(?P<targets>.+)"
)
_SKIP = re.compile(r"(?:请|麻烦)?(?:帮我)?(?:跳过|删除|取消)(?:下一站|下个巡检点|下一个巡检点)")
_SNAPSHOT = {"PLANNING":"规划中", "RUNNING":"执行中", "WAITING":"等待回执", "PAUSED":"已暂停",
             "BLOCKED":"任务受阻", "RECOVERY_REQUIRED":"待核对原操作", "SUCCEEDED":"已完成",
             "FAILED":"已失败", "CANCELED":"已取消", "REJECTED":"未受理"}


def _refuse(code: str, detail: str) -> Refused:
    return failure(Refused, detail, "duplex." + code, "retarget")


def _names(places) -> tuple[str, ...]:
    if type(places) not in (tuple, list, set, frozenset) or not places:
        raise _refuse("catalog_missing", "本站没有可核验的巡检点目录。")
    seen = set()
    for name in places:
        if (type(name) is not str or not _NAME.fullmatch(name) or name.isdecimal()
                or unicodedata.normalize("NFKC", name) != name or name.casefold() in seen):
            raise _refuse("catalog_invalid", "巡检点名称无效或存在重名，请核对站点目录。")
        seen.add(name.casefold())
    return tuple(places)


def places_from_catalog(catalog: dict) -> tuple[str, ...]:
    """Only accept exact place arguments. Resolve neither aliases nor other namespaces."""
    try:
        parameters = validate_catalog(catalog)["parameters"][NAVIGATION]
        entries = catalog["entities"][parameters["place"]["entity"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise _refuse("catalog_missing", "站点目录未声明可用的导航地点。") from exc
    if set(parameters) != {"place"} or any(alias != value for alias, value in entries.items()):
        raise _refuse("catalog_invalid", "巡检点须与导航参数一一同名。")
    return _names(tuple(entries))


def _text(value: str) -> str:
    if (type(value) is not str or not 1 <= len(value) <= 4096
            or not value.isprintable() or not value.strip()):
        raise ValueError("请输入 1 至 4096 个可显示的字符。")
    return value.strip().removesuffix("。").strip()


def validate_request(request: dict) -> None:
    """Reject caller-supplied state, tools and authority before looking up a replay."""
    if type(request) is not dict or set(request) != _FIELDS:
        raise ValueError("对话请求字段不完整或包含额外字段。")
    for field, pattern in (("id", r"[\w.-]{1,96}"), ("trace_id", r"[\w.:-]{1,128}"),
                           ("request_id", r"[\w.:-]{1,128}")):
        if type(request[field]) is not str or not re.fullmatch(pattern, request[field]):
            raise ValueError(f"{field} 格式无效")
    revision, active = request["revision"], request["active"]
    if (revision, active) != (None, None) and not (
            type(revision) is int and 0 <= revision < 2**63 and type(active) is int and 0 <= active < 16):
        raise ValueError("请同时提供有效的修订号和当前阶段，普通单步任务两项均为空。")
    _text(request["text"])


def stop_requested(text: str) -> bool:
    """Only an explicit stop request can preempt revision matching. It cannot brake."""
    text = unicodedata.normalize("NFKC", _text(text))
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return _STOP.fullmatch(text) is not None


def _targets(text: str, names: tuple[str, ...]) -> list[str]:
    targets = [item.strip() for item in re.split("[、，,]", text)]
    if len(targets) > 16 or any(target not in names for target in targets):
        raise _refuse("unknown_place", "请只用已登记的巡检点全名，多站之间用顿号分隔。")
    return targets


def _check_route(targets: list[str]) -> None:
    if not 2 <= len(targets) <= 16 or len(targets) != len(set(targets)):
        raise _refuse("invalid_route", "巡检路线需要 2 至 16 个不重复的站点，已完成站点不能重排。")


def _stages(targets: list[str]) -> list[str]:
    _check_route(targets)
    return ["前往" + target for target in targets]


def _ordered_stages(targets: list[str], conditions: str) -> list[str]:
    """Only admit a unique topological order. Enumeration order has no priority."""
    _check_route(targets)  # Bound the graph before expanding first/last constraints.
    prerequisites = {p: set() for p in targets}
    for clause in re.split("[，,；;]", conditions):
        clause = clause.strip()
        edge_sets = []
        for a in targets:
            if clause in ("先到"+a, "先去"+a, "先前往"+a):
                edge_sets.append([(a, b) for b in targets if b != a])
            if clause in ("最后到"+a, "最后去"+a, "最后前往"+a):
                edge_sets.append([(b, a) for b in targets if b != a])
            if clause.startswith(a + "排在"):
                for b in targets:
                    if clause == a + "排在" + b + "之前":
                        edge_sets.append([(a, b)])
                    if clause == a + "排在" + b + "之后":
                        edge_sets.append([(b, a)])
        if len(edge_sets) != 1:
            raise _refuse("invalid_constraint", "请用本次巡检点全名明确首站、末站或先后关系。")
        for earlier, later in edge_sets[0]:
            prerequisites[later].add(earlier)
    ordered = []
    while prerequisites:
        ready = [p for p, deps in prerequisites.items() if not deps]
        if not ready:
            raise _refuse("constraint_cycle", "巡检站点的先后要求有冲突，请重新确认。")
        if len(ready) != 1:
            raise _refuse("ambiguous_order", "有多个可行的巡检顺序，请补充站点之间的先后关系。")
        chosen, = ready
        ordered.append(chosen)
        del prerequisites[chosen]
        for deps in prerequisites.values():
            deps.discard(chosen)
    return _stages(ordered)


def patrol_stages(text: str, places) -> list[str]:
    """Produce the original ordered sequence. The owner stores stages[0] as task.text."""
    text = _text(text)
    constrained = _CONSTRAINED.fullmatch(text)
    if constrained:
        return _ordered_stages(_targets(constrained[1], _names(places)), constrained[2])
    match = _PATROL.fullmatch(text)
    if match:
        return _stages(_targets(match[1], _names(places)))
    clauses = re.split("[、，,]", text)
    if 2 <= len(clauses) <= 16:
        names = _names(places)
        targets = []
        for index, clause in enumerate(clauses):
            part = (_FIRST if index == 0 else _FOLLOWING).fullmatch(clause.strip())
            if not part or (index and part[1] == "最后" and index != len(clauses)-1):
                break
            targets.extend(_targets(part[2 if index else 1], names))
        else:
            return _stages(targets)
    raise _refuse("patrol_required", "请明确巡检顺序，例如“依次巡检前台、仓库”。")


def _position(task: dict, patrol: bool) -> tuple[list[str], int] | None:
    # A sequence with navigation-like prose has no route-edit authority.
    seq = task.get("sequence")
    if patrol is not True or type(seq) is not dict:
        return None
    pin = seq.get("route_binding")
    stages, active = seq.get("stages"), seq.get("active")
    if (type(pin) is not dict or set(pin) != {"scope_sha256", "request_sha256"}
            or any(type(v) is not str or not re.fullmatch("[0-9a-f]{64}", v) for v in pin.values())
            or type(stages) is not list or not 2 <= len(stages) <= 16
            or type(active) is not int or not 0 <= active < len(stages)
            or type(seq.get("revision")) is not int or seq["revision"] < 0
            or task.get("text") != stages[0]
            or any(type(s) is not str or not s.startswith("前往") or not _NAME.fullmatch(s[2:])
                   for s in stages) or len(stages) != len(set(stages))):
        return None
    return [s[2:] for s in stages], active


def _editable(task: dict, targets: list[str], active: int) -> bool:
    """One independently authorized navigation per stage. Reject ambiguous pending effects."""
    state = task.get("resume_state") if task.get("state") == "PAUSED" else task.get("state")
    steps, cursor = task.get("steps"), task.get("cursor")
    if (state not in ("PLANNING", "RUNNING", "WAITING") or type(steps) is not list
            or type(cursor) is not int or cursor != active
            or len(steps) != active + (state != "PLANNING")
            or any(task.get(field) is not None for field in ("program", "skill", "acceptance", "entity_binding"))):
        return False
    for index, step in enumerate(steps):
        if (type(step) is not dict or step.get("tool") != NAVIGATION
                or step.get("route_scope") != task["sequence"]["route_binding"]["scope_sha256"]
                or type(step.get("sequence_stage")) is not int or step["sequence_stage"] != index
                or step.get("args") != {"place": targets[index]}):
            return False
        verification = step.get("verification")
        required = verification.get("required") if type(verification) is dict else None
        if type(required) is not list or not required or any(type(s) is not str or not s for s in required):
            return False
        status, op = step.get("status"), step.get("operation_id")
        allowed = ("SUCCEEDED",) if index < active else ("PENDING", "RUNNING", "VERIFYING")
        if status not in allowed or op != (None if status == "PENDING" else f"{task['id']}/step/{index+1}"):
            return False
    return True


def _result(decision: str, code: str, detail: str, **fields) -> dict:
    return dict(decision=decision, code="duplex." + code, detail=detail, **fields)


def _anchored_edit(text: str, tail: list[str], names: tuple[str, ...]) -> list[str] | None:
    """One edit against the original, unissued suffix. Never resolve a missing anchor by index."""
    command = re.sub(r"[，,] *(?:其他|其余)照旧$", "", text.removeprefix("请"))
    remove = _REMOVE.fullmatch(command)
    move = _MOVE_TO.fullmatch(command)
    edit = remove or move or _INSERT_AT.fullmatch(command)
    if not edit:
        return None
    place = edit["place"]
    if (move and command.count("移到") != 1 or not move and not remove
            and sum(command.count(word) for word in ("之前加一站", "之后加一站", "之前插入", "之后插入")) != 1):
        raise _refuse("ambiguous_scope", "每次只能改动一个站点，请核对站名和位置。")
    revised = list(tail)
    if place not in names:
        raise _refuse("unknown_place", "请使用已登记的巡检点全名。")
    if remove or move:
        if place not in tail:
            raise _refuse("route_mismatch", "只能调整尚未开始的后续站点。")
        revised.remove(place)
        if remove:
            return revised
    anchor = edit["anchor"]
    if anchor not in revised:
        raise _refuse("route_mismatch", "请指定另一个尚未开始的站点作为位置依据。")
    index = revised.index(anchor) + (edit["side"] == "之后")
    revised.insert(index, place)
    return revised


def _named_replacement(text: str, current: str, tail: list[str], names: tuple[str, ...]) -> list[str] | None:
    """Resolve a spoken replacement only when every named anchor agrees with this snapshot."""
    change = _NAMED_NEXT.fullmatch(text)
    if change:
        matches = bool(tail and change["old"] == tail[0]
                       and (change["keep"] != "最后一站" or len(tail) > 1))
    else:
        change = _BETWEEN.fullmatch(text)
        if not change:
            return _anchored_edit(text, tail, names)
        matches = len(tail) == 2 and change["current"] == current and change["last"] == tail[-1]
    if not matches:
        raise _refuse("route_mismatch", "指定的站点顺序与当前路线不符，请核对当前位置和后续站点。")
    return _targets(change["new"], names) + tail[1:]


def decide(task: dict, request: dict, places, *, patrol: bool = False) -> dict:
    """Classify under the task owner's lock. Never trust a route pin supplied by the caller."""
    validate_request(request)
    if task.get("id") != request["id"] or task.get("trace_id") != request["trace_id"]:
        return _result("refused", "identity_mismatch", "任务与追踪号不匹配，请重新选择任务。")
    # A stale stage cannot authorize an edit, but it must not suppress the
    # safety handover. Identity, request validity and replay checks still hold.
    if (task.get("state") in ("RUNNING", "WAITING", "PAUSED", "PLANNING", "RECOVERY_REQUIRED")
            and stop_requested(request["text"])):
        return _result("handover_required", "stop_requested", STOP_DETAIL)
    text = _text(request["text"])
    position = _position(task, patrol)
    if _QUERY.fullmatch(text):
        detail = _SNAPSHOT.get(task.get("state"), "状态待核对")
        if position and task.get("state") != "SUCCEEDED":
            # The same task can outlive its directory or deployment. A plain
            # status read must still work without disclosing unbound locations.
            try:
                names = _names(places)
            except Refused:
                names = ()
            if not all(target in names for target in position[0]):
                return _result("status", "status", detail + "。")
            targets, active = position
            tail = "、".join(targets[active+1:]) or "无"
            detail += f"。第 {active+1}/{len(targets)} 站为{targets[active]}，后续站点为{tail}"
        return _result("status", "status", detail + "。")
    if position and (request["active"] != position[1] or request["revision"] != task["sequence"]["revision"]):
        return _result("refused", "stale_route", "任务阶段或路线版本已变，请刷新后再确认。")
    if not position:
        return _result("refused", "fixed_task", "此任务未授权更换目标，保留原任务与验收要求。")
    targets, active = position
    if not _editable(task, targets, active):
        return _result("refused", "state_locked", "当前任务或操作不允许改线，请核对原任务。")
    start = active + 1
    tail = targets[start:]
    try:
        names = _names(places)
        if any(target not in names for target in targets):
            raise _refuse("catalog_changed", "原巡检点与现有目录不符，请核对站点绑定。")
        named = _named_replacement(text, targets[active], tail, names)
        if named is not None:
            updated = named
        elif _SKIP.fullmatch(text):
            updated = tail[1:]
        else:
            match = _CHANGE.fullmatch(text)
            if not match:
                raise _refuse("ambiguous_scope", "请明确是当前目标、下一站还是后续路线。")
            requested = _targets(match["targets"], names)
            if len(requested) > 1 and not (match["append"] or match["replace"]):
                raise _refuse("one_target", "该操作一次只能指定一个站点。")
            if match["current"]:
                return _result("handover_required", "active_target",
                               "未更换当前目标。需原控制方受控停车、独立核验停稳并完成交接后重新授权。")
            if match["append"]:
                updated = tail + requested
            elif match["insert"]:
                updated = requested + tail
            elif match["next"]:
                updated = requested + tail[1:]
            else:
                updated = requested
        if not tail or not updated:
            raise _refuse("no_suffix", "至少须保留一个未开始的后续站点，当前不能这样改线。")
        if updated == tail:
            raise _refuse("unchanged", "巡检路线没有变化。")
        stages = _stages(targets[:start] + updated)
    except Refused as exc:
        return _result("refused", exc.code.removeprefix("duplex."), str(exc))
    return _result("revised", "suffix_revised", "当前站点保持不变，后续依次前往" + "、".join(updated) + "。",
                   from_stage=start, stages=stages[start:])
