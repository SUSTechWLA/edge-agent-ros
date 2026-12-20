"""SDD-161. External meeting-room audit using world truth, never planner state."""
from __future__ import annotations

import json

from tests.system.sdd161_world import SCENES, START, World, audit_world


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _wire(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _reachable(here, free):
    """Independent connectivity through observed 3x3 footprints, for inspection priority."""
    pending, reached = [here], {here}
    for x, y in pending:
        for p in ((x+1, y), (x-1, y), (x, y+1), (x, y-1)):
            if p not in reached and all((p[0]+dx, p[1]+dy) in free
                                        for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                reached.add(p)
                pending.append(p)
    return reached


def _audit(run):
    _require(type(run) is dict and {"scene", "mode", "task_id", "trace_id", "records",
                                    "final_observation", "report"} <= run.keys(), "missing_run_fields")
    scene, mode = run["scene"], run["mode"]
    _require(scene in SCENES and mode in ("edited", "original"), "invalid_scenario")
    task, trace = run["task_id"], run["trace_id"]
    edited = mode == "edited"
    records = run["records"]
    metrics = audit_world(scene, records)
    world = World(scene)
    # In this static fixture the view on return must be exactly the initial view,
    # at the final frame and energy established by independent replay.
    final = dict(world.observe(), frame=metrics["frames"], energy=metrics["final_energy"])
    _require(_wire(run["final_observation"]) == _wire(final), "wrong_final_observation")
    truth = {door["entity_id"]: door for door in world.truth()}
    meetings = {key for key, door in truth.items() if door["category"] == "会议室"}
    excluded = {key for key in meetings if edited and truth[key]["zone"] == "东区"}
    required = meetings - excluded
    _require(records[0]["command"]["kind"] == "move", "first_step_not_move")
    checked, free, events = set(), set(), set()
    discovered, checks = {}, []
    first_charge = None
    priority_choices = 0
    for frame, record in enumerate(records):
        view, cmd, receipt = record["observation"], record["command"], record["receipt"]
        _require(cmd["task_id"] == task and cmd["trace_id"] == trace, "wrong_order")
        _require(cmd["operation_id"] == f"{task}/floor/{frame+1}", "wrong_operation_id")
        _require(cmd["revision"] == (2 if edited and frame else 0), "wrong_revision")
        event = receipt["event_id"]
        _require(event not in events and receipt["stopped"] is True, "invalid_witness")
        events.add(event)
        free.update((x, y) for x, y, value in view["cells"] if value == 0)
        for door in view["doors"]:
            discovered.setdefault(door["entity_id"], frame)
        if cmd["kind"] == "charge" and first_charge is None:
            first_charge = receipt["frame"]
        if cmd["kind"] != "inspect":
            continue
        key = cmd["entity_id"]
        _require(key in required and key not in checked, "unexpected_inspection")
        _require(key in discovered and discovered[key] < frame, "inspection_without_prior_discovery")
        if edited:
            reachable = _reachable(tuple(view["pose"]), free)
            candidates = {k for k in required - checked
                          if k in discovered and tuple(truth[k]["point"]) in reachable}
            west = {k for k in candidates if truth[k]["zone"] == "西区"}
            if west and candidates - west:
                priority_choices += 1
            _require(not west or key in west, "west_not_prioritized")
        checked.add(key)
        checks.append(dict(truth[key], operation_id=cmd["operation_id"], event_id=event,
                           frame=receipt["frame"]))
    _require(discovered.keys() == truth.keys(), "missing_discovery")
    _require(checked == required, "missing_inspection")
    _require(first_charge is not None, "missing_charge")
    before = sum(check["frame"] < first_charge for check in checks)
    after = len(checks) - before
    _require(before and after, "no_checks_across_charge")
    review = sorted(check["entity_id"] for check in checks if check["outcome"] != "clear")
    report = dict(task_id=task, trace_id=trace, map_id=final["map_id"], revision=2 if edited else 0,
                  start=list(START), returned=list(START), scope="reachable_observed", checks=checks,
                  review=review, excluded=sorted(excluded), charges=metrics["charges"])
    _require(_wire(run["report"]) == _wire(report), "wrong_report")
    return dict(metrics, discovered=len(discovered), discovery_frames=discovered,
                required=len(required), checked=len(checked), review=len(review), excluded=len(excluded),
                first_charge_frame=first_charge, before_charge=before, after_charge=after,
                priority_choices=priority_choices)


def audit(run):
    """Return verified trial counts. Missing or inconsistent evidence always fails as ValueError."""
    try:
        return _audit(run)
    except (KeyError, TypeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError("malformed_trial") from exc
