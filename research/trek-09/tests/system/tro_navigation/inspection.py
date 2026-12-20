"""SDD-167. Observable-quality interventions against the SDD-161 station.

Only the station and scorer hold truth. Review executes recorded commands on a
fresh world; it never asks the policy whether a task or inspection was valid.
"""
from copy import deepcopy
from hashlib import sha256
from itertools import product
import json
import math

from exploration.survey_strategy import frontier
from navigation.open_floor import policy
from tests.system.sdd161_world import SCENES, START, World, audit_world
from .discovery import require

ARMS = ("legacy", "stop", "retry")
CASES = ("normal", "zero", "brief_gap", "persistent_gap", "silent_gap", "conflict",
         "brief_obstruction", "persistent_obstruction", "range3")
ORDER = ("把这层的会议室都检查一遍。只在门口观察，有人或看不清就标记待复核。"
         "电量低先回桩充电，回来接着查。最后回到出发点，报告检查结果。")
LIMIT = 2048


def design():
    return product(SCENES, CASES, ARMS)


def _wire(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _sample(raw, original, case, arm, sequence):
    """A local sensor perturbation; the station always retains unmodified truth."""
    view = deepcopy(raw)
    target = min((d for d in original["doors"] if d["category"] == "会议室"),
                 key=lambda d: math.dist(d["point"], START))["entity_id"]
    unstable = raw["frame"] == 1 and (sequence in (1, 2) or case.startswith("persistent"))
    complete, blocked = True, []
    if case == "silent_gap" or (unstable and case in ("brief_gap", "persistent_gap")):
        # Either unflagged from first sight, or flagged after the sign was seen.
        view["doors"] = [d for d in view["doors"] if d["entity_id"] != target]
        complete = case == "silent_gap"
    if case == "conflict" and sequence == 1:
        sign = next(d for d in view["doors"] if d["entity_id"] == target)
        sign["label"] += "异"
    if unstable and case in ("brief_obstruction", "persistent_obstruction"):
        prior = {tuple(row[:2]) for row in original["cells"] if row[2] == 0}
        signs = [d["point"] for d in view["doors"]]
        cell = min((r for r in view["cells"] if r[2] == 0 and tuple(r[:2]) in prior
                    and r[:2] not in signs and math.dist(r[:2], view["pose"]) >= 2),
                   key=lambda r: (math.dist(r[:2], view["pose"]), r[1], r[0]))
        cell[2] = 100
        blocked.append(cell[:2])
    if case == "range3":
        view["cells"] = [c for c in view["cells"] if math.dist(view["pose"], c[:2]) <= 3]
        view["doors"] = [d for d in view["doors"] if math.dist(view["pose"], d["point"]) <= 3]
    if arm != "legacy":
        view["perception"] = dict(sequence=sequence, doors_complete=complete, obstructions=blocked)
    return view, bool(blocked or not complete)


def _decide(state, view, arm, degraded):
    if arm == "stop" and degraded:
        return dict(status="BLOCKED", reason="quality_stop")
    try:
        policy.issue(state, view, frontier)
    except ValueError as exc:
        return dict(status="REJECTED", reason=str(exc))
    if state["pending"]:
        return dict(command=state["pending"])
    if state["reason"] == "awaiting_observation":
        return dict(resample=True)
    return dict(status=state["status"], reason=state["reason"], report=state.get("report"))


def _score(scene, text, task, trace, records, final, truth, status, report):
    """All world entities enter the denominator, even the permanently invisible one."""
    category = "实验室" if "实验室" in text else "会议室"
    wanted = {d["entity_id"]: d for d in truth if d["category"] == category}
    seen, actions, expected = set(), set(), []
    moves = charges = 0
    for record in records:
        cmd, receipt = record["command"], record["receipt"]
        require(cmd["operation_id"] not in actions, "duplicate_effect")
        actions.add(cmd["operation_id"])
        moves += cmd["kind"] == "move"
        charges += cmd["kind"] == "charge"
        if cmd["kind"] == "inspect":
            key = cmd["entity_id"]
            require(key in wanted and key not in seen, "unexpected_or_repeated_visit")
            seen.add(key)
            expected.append(dict(wanted[key], operation_id=cmd["operation_id"], frame=receipt["frame"],
                                 event_id=receipt["event_id"]))
    missing = sorted(wanted.keys() - seen)
    signed = False
    if status == "RETURNED":
        world = audit_world(scene, records)
        require(world["final_pose"] == final["pose"] == list(START), "failed_return")
        desired = dict(task_id=task, trace_id=trace, map_id=final["map_id"], revision=0,
                       start=list(START), returned=list(START), scope="reachable_observed",
                       charges=charges, checks=expected, excluded=[],
                       review=sorted(d["entity_id"] for d in expected if d["outcome"] != "clear"))
        require(_wire(report) == _wire(desired), "false_receipt")
        signed = not missing
    else:
        require(status in ("BLOCKED", "REJECTED", "TIMEOUT") and not report, "false_report")
    return dict(required=len(wanted), checked=len(seen), missing=missing,
                moves=moves, charges=charges, signed=signed)


def trial(scene, case, arm, replay=None):
    world = World(scene)
    original = world.observe()
    token = sha256(_wire([scene, case, arm]).encode()).hexdigest()[:16]
    task, trace = "o-"+token, "t-"+token
    text = ORDER.replace("会议室", "实验室") if case == "zero" else ORDER
    if replay is None:
        state = policy.start(task, trace, "local", text)
    records, samples, active, holds = [], [], set(), 0
    # Each action may be preceded by at most three re-observations.
    for sequence in range((LIMIT+1)*4):
        raw = world.observe()
        view, degraded = _sample(raw, original, case, arm, sequence)
        if replay is None:
            event = _decide(state, view, arm, degraded)
        else:
            require(sequence < len(replay["samples"]), "missing_observation")
            recorded = replay["samples"][sequence]
            require(_wire(recorded["sample"]) == _wire(view), "changed_sensor_input")
            event = recorded["decision"]
        entry = dict(sample=view, decision=event)
        samples.append(entry)
        if event.get("resample"):
            require(arm == "retry" and degraded and event == {"resample": True} and holds < 3,
                    "invalid_resampling")
            holds += 1
            continue
        if "command" not in event:
            status, reason, report = event["status"], event["reason"], event.get("report")
            break
        require(not degraded or arm == "legacy", "action_without_quality")
        cmd = event["command"]
        require(cmd["task_id"] == task and cmd["trace_id"] == trace and cmd["revision"] == 0
                and cmd["operation_id"] == f"{task}/floor/{raw['frame']+1}", "wrong_operation")
        active.update((x, y) for x, y, v in view["cells"] if v == 0)
        if cmd["kind"] == "move":
            x, y = cmd["point"]
            require(all((x+i, y+j) in active for i, j in product((-1, 0, 1), repeat=2)),
                    "unknown_footprint")
        if cmd["kind"] == "inspect":
            require(any(d["entity_id"] == cmd["entity_id"] and d["point"] == cmd["point"]
                        for d in view["doors"]), "unobserved_inspection")
        receipt = world.execute(cmd)
        records.append(dict(observation=raw, command=cmd, receipt=receipt))
        entry["receipt"] = receipt
        if replay is None:
            policy.acknowledge(state, receipt)
    else:
        status, reason, report = "TIMEOUT", "sample_limit", None
    score = _score(scene, text, task, trace, records, world.observe(), world.truth(), status, report)
    return dict(scene=scene, case=case, arm=arm, instruction=text, samples=samples, status=status,
                reason=reason, holds=holds, score=score)


def summary(rows):
    result = {}
    for case in CASES:
        result[case] = {}
        for arm in ARMS:
            group = [r for r in rows if r["case"] == case and r["arm"] == arm]
            result[case][arm] = dict(
                n=len(group), candidates=sum(r["status"] == "RETURNED" for r in group),
                signed=sum(r["score"]["signed"] for r in group),
                missing_in_reports=sum(len(r["score"]["missing"]) for r in group if r["status"] == "RETURNED"),
                moves=sum(r["score"]["moves"] for r in group),
                holds=sum(r["holds"] for r in group),
                reasons=[r["reason"] or r["status"] for r in group])
    return result
