"""SDD-181. Resolve the complete request before any legacy single-place shortcut."""
import os

from edge_contracts import mission_order as order
from edge_contracts.errors import Refused, failure


def _refusal(reason):
    return failure(Refused, "开放任务未派发，请核对完整要求与站点能力：" + reason,
                   "planner.mission_clarify", "planner")


def propose(text, caps, direct, allowed):
    candidates = [c for c in caps.values() if "mission_candidate" in c.get("outcomes", {})]
    path = os.environ.get("EDGE_MISSION_SKILL")
    approval = os.environ.get("EDGE_MISSION_SKILL_SHA256")
    try:
        skill = (path, approval) if candidates and path and approval else None
        clauses = order.compile_order(text, skill=skill, floor=bool(candidates))
    except (ValueError, OSError) as exc:
        raise _refusal("存在未确认的子句、类别或技能版本") from exc
    if not clauses:
        return None
    if direct is not None or not allowed or len(candidates) != 1:
        raise _refusal("需要唯一可用的开放任务提供者及完整委托")
    cap, = candidates
    if not order.compatible(cap):
        raise _refusal("站点契约、端点或供应状态不符")
    return [dict(tool=cap["id"], args=order.arguments(text, clauses, i)) for i in range(len(clauses))]
