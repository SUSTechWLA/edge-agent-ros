"""SDD-152. Derive the bounded dependency graph from one authoritative Journal snapshot."""
import re
from .skill_workflow import canonical_digest


SCHEMA = "edge.patrol_mission.v1"
_OBSERVE = re.compile(
    r"[，,。；;]\s*只在门口观察[，,]\s*有人或看不清就标记待复核[，,]\s*最后报告[。.]?\s*$")
OUTCOMES = ("clear", "occupied", "closed", "unknown")


def route_text(text, *, visits):
    """An extra observation requirement can only narrow a registered patrol."""
    if not isinstance(text, str):
        return text
    match = _OBSERVE.search(text)
    if not match:
        return text
    if not visits or not text.isprintable() or len(text) > 4096:
        raise ValueError("门口观察需要本站启用独立观察核验，未派发巡检。")
    return text[:match.start()]


def _check(ok):
    if not ok:
        raise ValueError("巡检目标、原操作或见证不一致，不能确认完成")


def _witness(step, op, place, visits):
    check = step["verification"]
    required = check["required"]
    decisions = check["decisions"]
    _check(isinstance(required, list) and required == sorted(set(required))
           and "verify.arrival" in required and len(required) == len(decisions))
    has_visit = "verify.visit" in required
    _check(visits is None or has_visit is visits)
    for service, decision in zip(required, decisions):
        _check(decision["service"] == service and decision["operation_id"] == op
               and decision["verdict"] == "pass")
    binding = step["entity_binding"]
    candidate = step["evidence"]
    stop = candidate["stop_witness"]
    arrival = decisions[required.index("verify.arrival")]["evidence"]
    _check(binding["label"] == place and candidate["entity_binding"] == binding
           and arrival["entity_id"] == binding["entity_id"] and stop["verified"] is True
           and stop["tool_operation_id"] == op and stop["event_id"]
           and arrival["stop_event_id"] == stop["event_id"] and candidate["motion_operation_id"]
           and arrival["motion_operation_id"] == stop["operation_id"] == candidate["motion_operation_id"])
    if not has_visit:
        return None
    record = decisions[required.index("verify.visit")]["evidence"]
    _check(record["place"] == place and record["stop_event_id"] == stop["event_id"]
           and all(record[k] == binding[k] for k in ("entity_id", "map_id", "map_revision"))
           and type(record["observed_ns"]) is int and record["observed_ns"] > 0
           and record["outcome"] in OUTCOMES)
    return {k:record[k] for k in ("outcome", "observed_ns", "entity_id")}


def _project(task, visits):
    seq = task["sequence"]
    pin = seq["route_binding"]
    stages, steps, active = seq["stages"], task["steps"], seq["active"]
    _check(2 <= len(stages) <= 16 and len(set(stages)) == len(stages)
           and 0 <= active < len(stages) and active <= len(steps) <= active + 1)
    stations, review = [], []
    previous = None
    for i, text in enumerate(stages):
        _check(text.startswith("前往") and text[2:])
        place = text[2:]
        # Stable across suffix edits. A replacement at the same index has a different identity.
        key = canonical_digest([task["id"], task["trace_id"], pin, i, text])
        node = dict(id=key, place=place, depends_on=previous, state="pending")
        if i < len(steps):
            step = steps[i]
            op = f"{task['id']}/step/{i+1}"
            _check(step["tool"] == "navigate_survey_place" and step["args"] == {"place":place}
                   and step["sequence_stage"] == i and step["route_scope"] == pin["scope_sha256"])
            if step.get("operation_id") is not None:
                _check(step["operation_id"] == op)
                node["operation_id"] = op
            if step["status"] == "SUCCEEDED":
                _check(node.get("operation_id") == op)
                observation = _witness(step, op, place, visits)
                if visits is None:
                    visits = observation is not None
                node["state"] = "verified"
                if observation:
                    node["observation"] = observation
                    if observation["outcome"] != "clear":
                        review.append(dict(place=place, reason=observation["outcome"]))
            else:
                node["state"] = step["status"].lower()
                _check(node["state"] != "verified")
        _check(i >= active or node["state"] == "verified")
        stations.append(node)
        previous = key
    complete = task["state"] == "SUCCEEDED" and all(n["state"] == "verified" for n in stations)
    return dict(schema=SCHEMA, task_id=task["id"], trace_id=task["trace_id"],
                revision=seq["revision"], active=active, state=task["state"], stations=stations,
                complete=complete, observations_complete=complete and all("observation" in s for s in stations),
                review=review, report_requires=[s["id"] for s in stations])


def mission(task, *, visits=None):
    """No I/O, no permission to change task state. Never expose service addresses or sensor frames."""
    try:
        return _project(task, visits)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("缺少可核验的巡检阶段") from exc


def require_prefix(task, *, visits):
    """Guard before planning a new leg. A receipt from an old target cannot discharge a dependency."""
    view = mission(task, visits=visits)
    _check(task["cursor"] == view["active"] == len(task["steps"]))


def require_completion(task, step, result):
    """Validate a proposed commit without changing the ledger, reading current site config or issuing I/O."""
    steps = task.get("steps")
    _check(isinstance(steps, list) and steps and step is steps[-1]
           and task.get("cursor") == len(steps)-1)
    candidate = dict(step, status="SUCCEEDED", evidence=result)
    view = mission(dict(task, steps=steps[:-1] + [candidate]))
    _check(view["active"] == len(steps)-1 and view["stations"][view["active"]]["state"] == "verified")
