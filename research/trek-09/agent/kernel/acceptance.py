"""SDD-104: the task-level acceptance gate between the last proven step and the task terminal state.

The kernel owns the task terminal state. This module only decides whether a task whose steps are
already independently proven may be written as SUCCEEDED: it pins the skill.acceptance service,
projects the committed step receipts into one bounded request and records the verdict. It never
dispatches a tool, never moves the body and never turns a failed step into a success, so every
failure mode ends in a recorded, non-passing result instead of an exception in the worker.
"""
import os

from edge_contracts.errors import CODE, Refused, failure
from edge_contracts.skill_workflow import canonical_digest
from edge_contracts.task_acceptance import (SCHEMA_VERSION, SERVICE, AcceptanceError, build_request,
                                            project_step, validate_request)


#: Admission switch. Goals already persisted remain binding when admission is disabled.
ENABLED_VALUES = frozenset({"on", "1", "true", "yes"})
UNAVAILABLE = "acceptance.unavailable"
DIGEST_MISMATCH = "acceptance.request_digest_mismatch"
GOAL_DIGEST_MISMATCH = "acceptance.goal_digest_mismatch"
OPERATION_SUFFIX = "/acceptance"
#: Admission has no steps, receipts or pin yet, so the goal is checked through the smallest
#: envelope the published contract accepts. The real identity is pinned at judgement time.
_PROBE_VERSION = "0"


def enabled():
    return os.getenv("EDGE_SKILL_ACCEPTANCE", "").strip().lower() in ENABLED_VALUES


def admit(goal, task_id):
    """Validate a submitted goal against the published contract and return its normalized form."""
    envelope = {"operation_id": f"{task_id}{OPERATION_SUFFIX}", "task_id": task_id,
                "task": {"id": task_id}, "steps": [], "world_state": {}, "goal": goal,
                "service": SERVICE, "plugin_id": SERVICE, "plugin_version": _PROBE_VERSION}
    return validate_request(envelope)["goal"]


def _plan_refused(code, message):
    return failure(Refused, f"{code}: {message}", code, "planner")


def bind_plan_goal(task):
    """Bind a taught workflow's declared goal without weakening the user's existing goal."""
    steps = task.get("steps") or []
    declared = [step.get("skill", {}).get("acceptance_goal")
                if isinstance(step, dict) and isinstance(step.get("skill"), dict) else None
                for step in steps]
    if not any(goal is not None for goal in declared):
        return None
    try:
        if any(goal is None for goal in declared):
            raise _plan_refused("acceptance.plan_goal_inconsistent", "every workflow step must retain its goal")
        goals = [admit(goal, task["id"]) for goal in declared]
        if any(canonical_digest(goal) != canonical_digest(goals[0]) for goal in goals[1:]):
            raise _plan_refused("acceptance.plan_goal_inconsistent", "workflow goals differ between steps")
        existing = task.get("acceptance")
        prior = admit(existing["goal"], task["id"]) if isinstance(existing, dict) else None
        merged = goals[0]
        if prior is not None:
            merged = {"operator_confirmation": {"required": prior["operator_confirmation"]["required"]
                       or merged["operator_confirmation"]["required"]}}
            for field in ("predicates", "witness"):
                unique = {canonical_digest(row): row for row in prior[field] + goals[0][field]}
                merged[field] = list(unique.values())
        merged = admit(merged, task["id"])
        if prior is not None and canonical_digest(prior) == canonical_digest(merged):
            return None  # An already-bound goal stays binding even if admission was turned off.
        if not enabled():
            raise _plan_refused("acceptance.disabled", "this workflow requires task-level acceptance")
        if isinstance(existing, dict) and existing.get("result") is not None:
            raise _plan_refused("acceptance.already_judged", "cannot replace a judged task's goal")
        submitted = existing.get("submitted_goal", existing.get("goal")) if isinstance(existing, dict) else None
        return {"goal": merged, "result": None, "submitted_goal": submitted}
    except (AcceptanceError, KeyError, TypeError) as exc:
        raise _plan_refused("acceptance.plan_goal_invalid", "invalid or oversized workflow goal") from exc


def _preserve_submission(record, stored):
    if isinstance(stored, dict) and "submitted_goal" in stored:
        record["submitted_goal"] = stored["submitted_goal"]
    return record


def _unavailable(goal, operation_id, pin, exc, stored=None):
    code = getattr(exc, "code", None)
    return _preserve_submission({"goal": goal, "result": {
        "schema_version": SCHEMA_VERSION, "operation_id": operation_id, "service": SERVICE,
        "plugin_id": (pin or {}).get("plugin_id"), "plugin_version": (pin or {}).get("plugin_version"),
        "binding": (pin or {}).get("binding"), "verdict": None, "reason_code": UNAVAILABLE,
        "request_digest": None, "goal_digest": None, "checks": [],
        "error": code if isinstance(code, str) and CODE.fullmatch(code) else UNAVAILABLE,
        "error_detail": str(exc)[:400]}}, stored)


def judge(task, services, trace=None, *, operation_id=None):
    """Return the acceptance record for a task whose steps are all proven, or None when no goal is bound."""
    stored = task.get("acceptance")
    if not isinstance(stored, dict) or not isinstance(stored.get("goal"), dict):
        return None
    if isinstance(stored.get("result"), dict):
        return stored  # A judged task keeps its original verdict and is never judged twice.
    goal = stored["goal"]
    operation_id = operation_id or f"{task['id']}{OPERATION_SUFFIX}"
    pin = None
    try:
        pin = services.snapshot().pin(SERVICE)
        request = build_request(task, goal, operation_id)
        # Validate exactly the body the transport will send. The digest covers the facts only,
        # so a receipt judged against another request can never be recorded as this task verdict.
        validated = validate_request({**request, "service": pin["service"], "plugin_id": pin["plugin_id"],
                                      "plugin_version": pin["plugin_version"],
                                      "dependencies": pin["dependencies"]})
        reply = services.accept(pin, request, trace)
        evidence = reply["evidence"]
        if evidence.get("request_digest") != validated["request_digest"]:
            raise AcceptanceError(DIGEST_MISMATCH, "receipt was judged against another request")
        if evidence.get("goal_digest") != validated["goal_digest"]:
            raise AcceptanceError(GOAL_DIGEST_MISMATCH, "receipt was judged against another goal")
        version = evidence.get("schema_version")
        return _preserve_submission({"goal": goal, "result": {
            "schema_version": version if type(version) is int else SCHEMA_VERSION,
            "operation_id": reply["operation_id"], "service": reply["service"],
            "plugin_id": reply["plugin_id"], "plugin_version": reply["plugin_version"],
            "binding": pin["binding"], "verdict": reply["verdict"], "reason_code": evidence["reason_code"],
            "request_digest": evidence.get("request_digest"), "goal_digest": evidence.get("goal_digest"),
            "checks": evidence["checks"]}}, stored)
    except Exception as exc:
        return _unavailable(goal, operation_id, pin, exc, stored)
