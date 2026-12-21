"""SDD-104: the task-level acceptance protocol of the skill.acceptance service.

Standard library only. This module is the Definition: it fixes what a consumer may send,
what a provider must answer and which machine codes exist. The decision policy belongs to
the provider (skill_acceptance/provider.py) and the task terminal state stays with the
kernel ledger, so nothing here dispatches, stores or authorizes anything.

A reply keeps the existing verification receipt shape (``service``, ``plugin_id``,
``plugin_version``, ``operation_id``, ``verdict``, ``evidence``) so the runtime
transport can carry it unchanged. Acceptance detail therefore lives inside ``evidence``:
``reason_code``, ``checks``, ``request_digest``, ``goal_digest`` and
``schema_version``.
"""
from __future__ import annotations

import copy
import math
import re

from .descriptor import DescriptorError, canonical
from .events import identifier
from .service_directory import NAME as SERVICE_NAME
from .skill_workflow import canonical_digest
from .task_program import STEP_ID_RE, TOOL_ID_RE, VALID_PREDICATE_OPS, normalize_predicate

#: The service name a consumer pins. The plugin identity behind it is deployment state.
SERVICE = "skill.acceptance"
SCHEMA_VERSION = 1

VERDICTS = ("pass", "fail", "unknown")

#: Budgets. Bounded work plus the request ceiling keep a decision well inside the
#: consumer transport timeout; no branch depends on a wall clock.
MAX_REQUEST_BYTES = 262144
MAX_REPLY_BYTES = 65536
MAX_STEPS = 16
MAX_PREDICATES = 16
MAX_WITNESS_ROWS = 16
MAX_WITNESS_SERVICES = 4
MAX_DECISIONS = 16
MAX_TEXT = 512
MAX_DEPTH = 24
MAX_OBSERVED = 64

PASS = "acceptance.goal_met"
FAIL_GOAL = "acceptance.goal_unmet"
FAIL_WITNESS = "acceptance.witness_rejected"
FAIL_OPERATOR = "acceptance.operator_rejected"
UNKNOWN_GOAL_ABSENT = "acceptance.goal_absent"
UNKNOWN_UNRESOLVED = "acceptance.goal_unresolved"
UNKNOWN_INCOMPARABLE = "acceptance.goal_incomparable"
UNKNOWN_WITNESS_MISSING = "acceptance.witness_missing"
UNKNOWN_WITNESS_MISMATCH = "acceptance.witness_mismatch"
UNKNOWN_WITNESS_UNKNOWN = "acceptance.witness_unknown"
UNKNOWN_OPERATOR_REQUIRED = "acceptance.operator_confirmation_required"
UNKNOWN_OPERATOR_MISMATCH = "acceptance.operator_confirmation_mismatch"

REASON_CODES = (
    PASS,
    FAIL_GOAL,
    FAIL_WITNESS,
    FAIL_OPERATOR,
    UNKNOWN_GOAL_ABSENT,
    UNKNOWN_UNRESOLVED,
    UNKNOWN_INCOMPARABLE,
    UNKNOWN_WITNESS_MISSING,
    UNKNOWN_WITNESS_MISMATCH,
    UNKNOWN_WITNESS_UNKNOWN,
    UNKNOWN_OPERATOR_REQUIRED,
    UNKNOWN_OPERATOR_MISMATCH,
)

#: Request-level refusals. The provider answers with an error and never returns a verdict.
INVALID_REQUEST = "acceptance.invalid_request"
IDENTITY_MISMATCH = "acceptance.identity_mismatch"
REQUEST_TOO_LARGE = "acceptance.request_too_large"

_ID = STEP_ID_RE.pattern
_PATH = rf"{_ID}(?:\.{_ID})*"
#: ``$steps.<id>.output.<path>`` reads a step receipt; a bare ``<path>`` reads world_state.
STEP_REF_RE = re.compile(rf"\$steps\.({_ID})\.output\.({_PATH})")
WORLD_REF_RE = re.compile(_PATH)

_TOP = frozenset({"operation_id", "task_id", "trace_id", "task", "steps", "world_state", "goal",
                  "operator_confirmation", "service", "plugin_id", "plugin_version", "dependencies"})
_REQUIRED = frozenset({"operation_id", "task_id", "task", "steps", "world_state", "goal",
                       "service", "plugin_id", "plugin_version"})
_TASK = frozenset({"id", "text", "state", "cursor"})
_STEP = frozenset({"id", "tool", "status", "operation_id", "binding", "version", "evidence", "decisions"})
_STEP_REQUIRED = frozenset({"id", "tool", "status", "operation_id", "evidence", "decisions"})
_DECISION = frozenset({"service", "plugin_id", "plugin_version", "operation_id", "verdict", "evidence"})
_DECISION_REQUIRED = frozenset({"service", "operation_id", "verdict"})
_GOAL = frozenset({"predicates", "witness", "operator_confirmation"})
_WITNESS = frozenset({"step", "services"})
_CONFIRMATION = frozenset({"task_id", "confirmed", "by"})
_REPLY = frozenset({"service", "plugin_id", "plugin_version", "operation_id", "verdict", "evidence"})
_DECISION_FIELDS = tuple(_DECISION)
_VERDICTS = VERDICTS
_EVIDENCE = frozenset({"schema_version", "reason_code", "checks", "request_digest", "goal_digest"})
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_STATUS_RE = re.compile(r"[A-Z][A-Z_]{0,31}")


class AcceptanceError(ValueError):
    """A request or reply breaks the acceptance contract; nothing was judged."""

    def __init__(self, code, detail):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


def _fail(detail, code=INVALID_REQUEST):
    raise AcceptanceError(code, detail)


def _object(raw, allowed, required, where):
    if not isinstance(raw, dict) or not required <= set(raw) <= allowed:
        _fail(f"{where} must be an object with {sorted(required)}")
    return raw


def _text(value, where, *, limit):
    if not isinstance(value, str) or not value or len(value) > limit:
        _fail(f"{where} must be a non-empty string of at most {limit} characters")
    return value


def _identifier(value, where):
    if not isinstance(value, str):
        _fail(f"{where} must be a string identifier")
    try:
        identifier(value, where)
    except ValueError:
        _fail(f"{where} must be a 1 to 240 character identifier")
    return value


def _bounded(value, *, where, depth=0):
    """Reject anything that is not bounded JSON: depth, key type, number range and shape."""
    if depth > MAX_DEPTH:
        _fail(f"{where} nests deeper than {MAX_DEPTH}")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                _fail(f"{where} must use string keys")
            _bounded(item, where=f"{where}.{key}", depth=depth + 1)
    elif isinstance(value, list):
        for position, item in enumerate(value):
            _bounded(item, where=f"{where}[{position}]", depth=depth + 1)
    elif isinstance(value, bool) or value is None or isinstance(value, str):
        return
    elif isinstance(value, float):
        if not math.isfinite(value):
            _fail(f"{where} must be a finite number")
    elif isinstance(value, int):
        if abs(value) > (1 << 53) - 1:
            _fail(f"{where} must stay inside the interoperable integer range")
    else:
        _fail(f"{where} must be JSON")


def _check_ref(ref, where):
    if STEP_REF_RE.fullmatch(ref) is None and WORLD_REF_RE.fullmatch(ref) is None:
        _fail(f"{where} must be $steps.<id>.output.<path> or a world path")


def _check_refs(value, *, where, depth=0):
    if depth > MAX_DEPTH:
        _fail(f"{where} nests deeper than {MAX_DEPTH}")
    if isinstance(value, dict):
        for key, item in value.items():
            _check_refs(item, where=f"{where}.{key}", depth=depth + 1)
    elif isinstance(value, list):
        for position, item in enumerate(value):
            _check_refs(item, where=f"{where}[{position}]", depth=depth + 1)
    elif isinstance(value, str) and value.startswith("$"):
        _check_ref(value, where)


def _step(raw, where):
    raw = _object(raw, _STEP, _STEP_REQUIRED, where)
    step_id = raw["id"]
    if not isinstance(step_id, str) or STEP_ID_RE.fullmatch(step_id) is None:
        _fail(f"{where}.id is invalid")
    tool = raw["tool"]
    if not isinstance(tool, str) or TOOL_ID_RE.fullmatch(tool) is None:
        _fail(f"{where}.tool is invalid")
    status = raw["status"]
    if not isinstance(status, str) or _STATUS_RE.fullmatch(status) is None:
        _fail(f"{where}.status is invalid")
    if not isinstance(raw["evidence"], dict):
        _fail(f"{where}.evidence must be an object")
    decisions = raw["decisions"]
    if not isinstance(decisions, list) or len(decisions) > MAX_DECISIONS:
        _fail(f"{where}.decisions must be a list of at most {MAX_DECISIONS} decisions")
    entry = {"id": step_id, "tool": tool, "status": status,
             "operation_id": _identifier(raw["operation_id"], f"{where}.operation_id"),
             "evidence": copy.deepcopy(raw["evidence"]), "decisions": []}
    for field, limit in (("binding", 128), ("version", 64)):
        if field in raw:
            entry[field] = _text(raw[field], f"{where}.{field}", limit=limit)
    for position, decision in enumerate(decisions):
        decision_where = f"{where}.decisions[{position}]"
        decision = _object(decision, _DECISION, _DECISION_REQUIRED, decision_where)
        verdict = decision["verdict"]
        if verdict not in VERDICTS:
            _fail(f"{decision_where}.verdict is unsupported")
        row = {"service": _text(decision["service"], f"{decision_where}.service", limit=64),
               "operation_id": _identifier(decision["operation_id"], f"{decision_where}.operation_id"),
               "verdict": verdict}
        for field in ("plugin_id", "plugin_version"):
            if field in decision:
                row[field] = _text(decision[field], f"{decision_where}.{field}", limit=64)
        if "evidence" in decision:
            if not isinstance(decision["evidence"], dict):
                _fail(f"{decision_where}.evidence must be an object")
            row["evidence"] = copy.deepcopy(decision["evidence"])
        entry["decisions"].append(row)
    return entry


def _witness(raw, where):
    raw = _object(raw, _WITNESS, _WITNESS, where)
    step_id = raw["step"]
    if not isinstance(step_id, str) or STEP_ID_RE.fullmatch(step_id) is None:
        _fail(f"{where}.step is invalid")
    services = raw["services"]
    if (not isinstance(services, list) or not services or len(services) > MAX_WITNESS_SERVICES
            or any(not isinstance(name, str) or SERVICE_NAME.fullmatch(name) is None for name in services)
            or len(services) != len(set(services))):
        _fail(f"{where}.services must be a list of at most {MAX_WITNESS_SERVICES} unique service names")
    return {"step": step_id, "services": list(services)}


def _goal(raw, where):
    raw = _object(raw, _GOAL, frozenset(), where)
    predicates = raw.get("predicates", [])
    if not isinstance(predicates, list) or len(predicates) > MAX_PREDICATES:
        _fail(f"{where}.predicates must be a list of at most {MAX_PREDICATES} predicates")
    rows = []
    for position, predicate in enumerate(predicates):
        predicate_where = f"{where}.predicates[{position}]"
        entry = normalize_predicate(predicate, where=predicate_where, code=INVALID_REQUEST,
                                    error=AcceptanceError)
        _check_ref(entry["ref"], f"{predicate_where}.ref")
        if "value" in entry:
            _check_refs(entry["value"], where=f"{predicate_where}.value")
        rows.append(entry)
    witness = raw.get("witness", [])
    if not isinstance(witness, list) or len(witness) > MAX_WITNESS_ROWS:
        _fail(f"{where}.witness must be a list of at most {MAX_WITNESS_ROWS} rows")
    witness_rows = [_witness(row, f"{where}.witness[{position}]") for position, row in enumerate(witness)]
    confirmation = _object(raw.get("operator_confirmation", {"required": False}), frozenset({"required"}),
                           frozenset({"required"}), f"{where}.operator_confirmation")
    if not isinstance(confirmation["required"], bool):
        _fail(f"{where}.operator_confirmation.required must be a boolean")
    return {"predicates": rows, "witness": witness_rows,
            "operator_confirmation": {"required": confirmation["required"]}}


def validate_request(raw):
    """Validate and normalize an acceptance request. Raises AcceptanceError and judges nothing.

    Unknown fields are refused everywhere, so a consumer cannot smuggle raw images, point
    clouds or event streams past the request ceiling.
    """
    raw = _object(raw, _TOP, _REQUIRED, "request")
    _bounded(raw, where="request")
    try:
        canonical(raw)
    except (DescriptorError, ValueError, UnicodeError, RecursionError):
        _fail("request must be interoperable JSON")

    operation_id = _identifier(raw["operation_id"], "request.operation_id")
    task_id = _identifier(raw["task_id"], "request.task_id")
    trace_id = _identifier(raw["trace_id"], "request.trace_id") if "trace_id" in raw else None

    task_raw = _object(raw["task"], _TASK, frozenset({"id"}), "request.task")
    if _identifier(task_raw["id"], "request.task.id") != task_id:
        _fail("request.task.id must equal request.task_id")
    task = {"id": task_id}
    for field, limit in (("text", MAX_TEXT), ("state", 32)):
        if field in task_raw:
            task[field] = _text(task_raw[field], f"request.task.{field}", limit=limit)
    if "cursor" in task_raw:
        cursor = task_raw["cursor"]
        if type(cursor) is not int or cursor < 0:
            _fail("request.task.cursor must be a non-negative integer")
        task["cursor"] = cursor

    steps_raw = raw["steps"]
    if not isinstance(steps_raw, list) or len(steps_raw) > MAX_STEPS:
        _fail(f"request.steps must be a list of at most {MAX_STEPS} steps")
    steps, seen = [], set()
    for position, step in enumerate(steps_raw):
        entry = _step(step, f"request.steps[{position}]")
        if entry["id"] in seen:
            _fail(f"request.steps[{position}].id {entry['id']!r} is duplicated")
        seen.add(entry["id"])
        steps.append(entry)

    world_state = raw["world_state"]
    if not isinstance(world_state, dict):
        _fail("request.world_state must be an object")

    goal = _goal(raw["goal"], "request.goal")

    confirmation = None
    if "operator_confirmation" in raw:
        confirmation_raw = _object(raw["operator_confirmation"], _CONFIRMATION,
                                   frozenset({"task_id", "confirmed"}), "request.operator_confirmation")
        if not isinstance(confirmation_raw["confirmed"], bool):
            _fail("request.operator_confirmation.confirmed must be a boolean")
        confirmation = {"task_id": _identifier(confirmation_raw["task_id"],
                                               "request.operator_confirmation.task_id"),
                        "confirmed": confirmation_raw["confirmed"]}
        if "by" in confirmation_raw:
            confirmation["by"] = _text(confirmation_raw["by"], "request.operator_confirmation.by", limit=64)

    identity = {field: _text(raw[field], f"request.{field}", limit=64)
                for field in ("service", "plugin_id", "plugin_version")}
    dependencies = raw.get("dependencies", {})
    if not isinstance(dependencies, dict):
        _fail("request.dependencies must be an object")

    facts = {"task": task, "steps": steps, "world_state": copy.deepcopy(world_state), "goal": goal,
             "operator_confirmation": confirmation}
    return {"operation_id": operation_id, "task_id": task_id, "trace_id": trace_id, **facts,
            "identity": identity, "dependencies": copy.deepcopy(dependencies),
            "request_digest": canonical_digest(facts), "goal_digest": canonical_digest(goal)}


def build_reply(identity, *, operation_id, verdict, reason_code, checks, request_digest, goal_digest):
    """Assemble the fixed reply shape for the identity the request was pinned to."""
    _object(identity, frozenset({"service", "plugin_id", "plugin_version"}),
            frozenset({"service", "plugin_id", "plugin_version"}), "identity")
    if verdict not in VERDICTS:
        _fail(f"verdict {verdict!r} is unsupported")
    if reason_code not in REASON_CODES:
        _fail(f"reason_code {reason_code!r} is not a published reason code")
    if not isinstance(checks, list) or not checks:
        _fail("checks must be a non-empty list")
    return {"service": identity["service"], "plugin_id": identity["plugin_id"],
            "plugin_version": identity["plugin_version"], "operation_id": operation_id, "verdict": verdict,
            "evidence": {"schema_version": SCHEMA_VERSION, "reason_code": reason_code, "checks": checks,
                         "request_digest": request_digest, "goal_digest": goal_digest}}


def _digest(value, where):
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        _fail(f"{where} must be a lowercase SHA-256 digest")
    return value


def validate_reply(raw):
    """Reject malformed or internally contradictory receipts before the ledger records them."""
    raw = _object(raw, _REPLY, _REPLY, "reply")
    _bounded(raw, where="reply")
    try:
        if len(canonical(raw)) > MAX_REPLY_BYTES:
            _fail("reply exceeds the byte budget")
    except (DescriptorError, ValueError, UnicodeError, RecursionError) as error:
        if isinstance(error, AcceptanceError):
            raise
        _fail("reply must be interoperable JSON")
    for field in ("service", "plugin_id", "plugin_version"):
        _text(raw[field], f"reply.{field}", limit=64)
    _identifier(raw["operation_id"], "reply.operation_id")
    if raw["verdict"] not in VERDICTS:
        _fail("reply.verdict is unsupported")
    evidence = _object(raw["evidence"], _EVIDENCE, _EVIDENCE, "reply.evidence")
    if type(evidence["schema_version"]) is not int or evidence["schema_version"] != SCHEMA_VERSION:
        _fail("reply.evidence.schema_version is unsupported")
    for field in ("request_digest", "goal_digest"):
        _digest(evidence[field], f"reply.evidence.{field}")
    reason = evidence["reason_code"]
    if reason not in REASON_CODES:
        _fail("reply.evidence.reason_code must be a published reason code")
    checks = evidence["checks"]
    if (not isinstance(checks, list) or not checks
            or len(checks) > MAX_PREDICATES + MAX_WITNESS_ROWS * MAX_WITNESS_SERVICES + 1):
        _fail("reply.evidence.checks must be a non-empty bounded list")
    reasons = {
        "predicate": {"fail": {FAIL_GOAL}, "unknown": {UNKNOWN_UNRESOLVED, UNKNOWN_INCOMPARABLE}},
        "witness": {"fail": {FAIL_WITNESS}, "unknown": {UNKNOWN_WITNESS_MISSING,
                    UNKNOWN_WITNESS_MISMATCH, UNKNOWN_WITNESS_UNKNOWN}},
        "operator": {"fail": {FAIL_OPERATOR}, "unknown": {UNKNOWN_OPERATOR_REQUIRED, UNKNOWN_OPERATOR_MISMATCH}},
        "goal": {"unknown": {UNKNOWN_GOAL_ABSENT}},
    }
    for position, check in enumerate(checks):
        if (not isinstance(check, dict) or check.get("result") not in VERDICTS
                or not isinstance(check.get("kind"), str) or check["kind"] not in reasons):
            _fail(f"reply.evidence.checks[{position}] must carry a known kind and result")
        result = check["result"]
        if result == "pass":
            if check["kind"] == "goal" or "reason" in check:
                _fail("a passing check cannot carry a rejection reason")
        elif check.get("reason") not in reasons[check["kind"]].get(result, set()):
            _fail("a non-passing check must carry a matching reason")
    selected = next((check for check in checks if check["result"] == "fail"), None)
    if selected is None:
        selected = next((check for check in checks if check["result"] == "unknown"), None)
    expected = (selected["result"], selected["reason"]) if selected else ("pass", PASS)
    if (raw["verdict"], reason) != expected:
        _fail("reply verdict and reason contradict its checks")
    return raw


def _project_text(value, limit):
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


def _project_identifier(value):
    if not isinstance(value, str):
        return None
    try:
        identifier(value, "identifier")
    except ValueError:
        return None
    return value


def project_step(index, step):
    """Project one committed step into the request shape, or None when it cannot be carried.

    Skipping a step only turns a satisfied reference into an unresolved one, so the gate can
    never become more permissive than the evidence it was given.
    """
    operation_id = _project_identifier(step.get("operation_id"))
    tool = step.get("tool")
    status = _project_text(step.get("status"), 32)
    if not operation_id or not status or not isinstance(tool, str) or TOOL_ID_RE.fullmatch(tool) is None:
        return None
    evidence = step.get("evidence")
    row = {"id": f"s{index}", "tool": tool, "status": status, "operation_id": operation_id,
           "evidence": evidence if isinstance(evidence, dict) else {}, "decisions": []}
    for field, limit in (("binding", 128), ("version", 64)):
        value = _project_text(step.get(field), limit)
        if value is not None:
            row[field] = value
    verification = step.get("verification")
    decisions = verification.get("decisions") if isinstance(verification, dict) else []
    for decision in decisions if isinstance(decisions, list) else []:
        if not isinstance(decision, dict):
            continue
        projected = {field: decision[field] for field in _DECISION_FIELDS if field in decision}
        if not (_project_text(projected.get("service"), 64) and _project_identifier(projected.get("operation_id"))
                and projected.get("verdict") in _VERDICTS):
            continue  # A malformed decision can only leave its witness unproven.
        for field in ("plugin_id", "plugin_version"):
            if field in projected and _project_text(projected[field], 64) is None:
                del projected[field]
        if not isinstance(projected.get("evidence", {}), dict):
            projected.pop("evidence", None)
        row["decisions"].append(projected)
    return row


def build_request(task, goal, operation_id):
    """Assemble the bounded request from facts the kernel already committed.

    ``world_state`` stays empty: the kernel never invents a fact it does not own, so a predicate
    that reads a world path resolves to unknown instead of to a guess.
    """
    steps = []
    for index, step in enumerate(task.get("steps") or [], 1):
        row = project_step(index, step) if isinstance(step, dict) and step.get("operation_id") else None
        if row is not None:
            steps.append(row)
    request = {"operation_id": operation_id, "task_id": task["id"], "task": {"id": task["id"]},
               "steps": steps, "world_state": {}, "goal": goal}
    trace_id = _project_identifier(task.get("trace_id"))
    if trace_id is not None:
        request["trace_id"] = trace_id
    cursor = task.get("cursor")
    if type(cursor) is int and cursor >= 0:
        request["task"]["cursor"] = cursor
    return request


def validate_pass_record(record, *, task_id, request_digest=None):
    """Check an archived pass's identity and goal; optionally bind an expected facts digest.

    Digests establish content identity, not authenticity of administrator-provided archives.
    Exporters with owner task facts must use validate_stored_pass instead.
    """
    return _bound_pass(record, task_id, f"{task_id}/acceptance", request_digest)


def _bound_pass(record, task_id, operation_id, request_digest=None):
    stored = _object(record, frozenset({"goal", "result", "submitted_goal"}),
                     frozenset({"goal", "result"}), "acceptance")
    fields = (_REPLY - {"evidence"}) | _EVIDENCE | {"binding"}
    result = _object(stored["result"], fields, fields, "acceptance.result")
    task_id = _identifier(task_id, "task.id")
    if result["operation_id"] != operation_id or result["service"] != SERVICE:
        _fail("stored acceptance identity does not match the task")
    _digest(result["binding"], "acceptance.result.binding")
    reply = {field: result[field] for field in _REPLY - {"evidence"}}
    reply["evidence"] = {field: result[field] for field in _EVIDENCE}
    validate_reply(reply)
    if result["verdict"] != "pass":
        _fail("stored acceptance is not a passing verdict")
    normalized = validate_request({"task_id": task_id, "task": {"id": task_id}, "steps": [],
        "world_state": {}, "goal": stored["goal"], **{field: result[field] for field in
        ("operation_id", "service", "plugin_id", "plugin_version")}})
    if result["goal_digest"] != normalized["goal_digest"]:
        _fail("stored acceptance digest does not match the goal")
    if request_digest is not None:
        _digest(request_digest, "expected request_digest")
        if result["request_digest"] != request_digest:
            _fail("stored acceptance digest does not match the expected task facts")
    return normalized["goal"]


def validate_stored_pass(task):
    """Return a bound goal only for a pass tied to these exact exported owner facts.

    Old tasks without an acceptance record return None. This checks content identity, not
    authenticity: only the authorized owner may supply task exports and service bindings.
    """
    if not isinstance(task, dict):
        _fail("task must be an object")
    stored = task.get("acceptance")
    if stored is None:
        return None
    goal = validate_pass_record(stored, task_id=task.get("id"))
    return _check_facts(task, stored, goal)


def _check_facts(task, stored, goal):
    result = stored["result"]
    request = build_request(task, goal, result["operation_id"])
    request.update({field: result[field] for field in ("service", "plugin_id", "plugin_version")})
    normalized = validate_request(request)
    if result["request_digest"] != normalized["request_digest"]:
        _fail("stored acceptance digest does not match the task facts")
    return goal


def program_scope(task, end):
    """Project one completed child invocation with local s1..sN and original operation IDs."""
    steps = task.get("steps") if isinstance(task, dict) else None
    if not isinstance(steps, list) or type(end) is not int or not 1 <= end <= len(steps):
        _fail("invalid program acceptance position")
    meta = steps[end - 1].get("program") if isinstance(steps[end - 1], dict) else None
    if (not isinstance(meta, dict) or not meta.get("skill_id") or not isinstance(meta.get("goal"), dict)
            or type(meta.get("stage")) is not int or not 1 <= meta["stage"] <= min(MAX_STEPS, end)):
        _fail("missing child acceptance scope")
    count = meta["stage"]
    rows = steps[end-count:end]
    identity = ("step_id", "iterations", "digest", "skill_id", "skill_version", "skill_digest")
    for i, row in enumerate(rows, 1):
        item = row.get("program") if isinstance(row, dict) else None
        if (not isinstance(item, dict) or item.get("stage") != i or row.get("status") != "SUCCEEDED"
                or row.get("operation_id") != f"{task.get('id')}/step/{end-count+i}"
                or any(k not in item or item[k] != meta.get(k) for k in identity)):
            _fail("child facts do not belong to one completed invocation")
    return {"id": task.get("id"), "trace_id": task.get("trace_id"), "cursor": count,
            "steps": rows, "acceptance": {"goal": meta["goal"]}}


def validate_program_pass(task, end):
    """Bind a child pass to its occurrence, instantiated goal and exact local step facts."""
    scope = program_scope(task, end)
    stored = scope["steps"][-1].get("program_acceptance")
    goal = _bound_pass(stored, scope["id"], f"{scope['id']}/step/{end}/acceptance")
    if canonical_digest(goal) != canonical_digest(scope["acceptance"]["goal"]):
        _fail("child verdict was judged against a different goal")
    return _check_facts(scope, stored, goal)
