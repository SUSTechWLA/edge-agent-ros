"""SDD-104: bounded task programs with typed steps, data flow, branching and sub-skills.

Standard library only. Every program is checked statically before anything is
dispatched: an illegal program never reaches a provider, a lease or a witness.
The executor still owns authorization, operation IDs, leases and witnesses; this
module only decides whether a program may be executed at all.
"""
from __future__ import annotations

import copy
import re

from edge_contracts.skill_workflow import (
    SKILL_ID_RE,
    TOOL_ID_RE,
    VALID_PREDICATE_OPS,
    VALID_STAGE_EFFECTS,
    canonical_digest,
)

SCHEMA_VERSION = 1
MAX_STEPS = 16
MAX_LOOP_ITERATIONS = 4
MAX_LOOP_NESTING = 2
STEP_KINDS = ("tool", "skill", "branch", "loop")
PARAM_TYPES = ("object", "place", "pose", "region", "number", "enum", "string")
EFFECT_RANK = {effect: rank for rank, effect in enumerate(VALID_STAGE_EFFECTS)}
MOTION_EFFECT = "actuation"

PROGRAM_ID_RE = re.compile(r"[a-z][a-z0-9_-]{1,63}")
STEP_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
PARAM_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
PARAM_REF_RE = re.compile(r"\$params\.([a-z][a-z0-9_]{0,31})")
STEP_REF_RE = re.compile(r"\$steps\.([a-z][a-z0-9_]{0,31})\.output\.([a-z][a-z0-9_]{0,31})")
_SKILL_DIGEST_RE = re.compile(r"(?:sha256:)?[0-9a-fA-F]{64}")

#: Every static check, in evaluation order. A failing program raises ProgramError
#: carrying exactly one of these codes and dispatches nothing.
CHECKS = (
    "program.schema",
    "program.step_shape",
    "program.step_limit",
    "program.bad_reference",
    "program.unregistered_tool",
    "program.unregistered_skill",
    "program.effect_exceeds_tool",
    "program.missing_witness",
    "program.unbounded_loop",
    "program.site_literal",
)

_TOP_FIELDS = frozenset({"schema_version", "program_id", "params", "steps", "digest"})
_PARAM_FIELDS = frozenset({"type", "domain", "resolver", "model_fillable"})
_STEP_FIELDS = {
    "tool": frozenset({"id", "kind", "tool", "args", "effect", "evidence_required", "when", "on_failure"}),
    "skill": frozenset({"id", "kind", "skill", "version", "digest", "args", "effect",
                        "evidence_required", "when", "on_failure"}),
    "branch": frozenset({"id", "kind", "cases", "default_goto", "when", "on_failure"}),
    "loop": frozenset({"id", "kind", "body", "max_iterations", "when", "on_failure"}),
}
_STEP_REQUIRED = {
    "tool": frozenset({"id", "kind", "tool"}),
    "skill": frozenset({"id", "kind", "skill"}),
    "branch": frozenset({"id", "kind", "cases"}),
    # A missing or out-of-range bound belongs to program.unbounded_loop, not to the shape check.
    "loop": frozenset({"id", "kind", "body"}),
}
_VALUE_OPS = frozenset(VALID_PREDICATE_OPS) - {"truthy", "falsy"}


class ProgramError(ValueError):
    """A task program failed a static check; nothing was dispatched."""

    def __init__(self, code, detail):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


def _fail(code, detail):
    raise ProgramError(code, detail)


def _is_int(value):
    return type(value) is int


def _declared_effect(capability):
    """The effect a registered capability declares, or None when the entry is unusable."""
    return capability.get("effect") if isinstance(capability, dict) else None


def _known_effect(value):
    return isinstance(value, str) and value in EFFECT_RANK


def _params(raw):
    if not isinstance(raw, dict):
        _fail("program.schema", "params must be an object")
    params = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or PARAM_NAME_RE.fullmatch(name) is None:
            _fail("program.schema", f"params.{name} is not a valid parameter name")
        if not isinstance(spec, dict) or "type" not in spec or not set(spec) <= _PARAM_FIELDS:
            _fail("program.schema", f"params.{name} must be an object with a supported type")
        if spec["type"] not in PARAM_TYPES:
            _fail("program.schema", f"params.{name}.type {spec['type']!r} is unsupported")
        entry = {"type": spec["type"]}
        if "domain" in spec:
            domain = spec["domain"]
            if not isinstance(domain, list) or any(not isinstance(v, (str, int, float, bool)) for v in domain):
                _fail("program.schema", f"params.{name}.domain must be a list of scalars")
            entry["domain"] = copy.deepcopy(domain)
        if "resolver" in spec:
            if not isinstance(spec["resolver"], str) or not spec["resolver"]:
                _fail("program.schema", f"params.{name}.resolver must be a non-empty string")
            entry["resolver"] = spec["resolver"]
        if "model_fillable" in spec:
            if not isinstance(spec["model_fillable"], bool):
                _fail("program.schema", f"params.{name}.model_fillable must be a boolean")
            entry["model_fillable"] = spec["model_fillable"]
        params[name] = entry
    return params


def normalize_predicate(raw, *, where, code, error=ProgramError):
    """Validate one ``{ref, op, value?}`` predicate and return its normalized form.

    ``code`` and ``error`` are the caller's refusal: the program IR reports
    ``program.step_shape`` with ProgramError while task acceptance reports
    ``acceptance.invalid_request`` with AcceptanceError. Reference syntax stays with the
    caller, because the two contracts resolve different reference vocabularies.
    """
    def fail(detail):
        raise error(code, detail)

    if not isinstance(raw, dict) or not {"ref", "op"} <= set(raw) <= {"ref", "op", "value"}:
        fail(f"{where} must be an object with ref and op")
    if not isinstance(raw["ref"], str) or not raw["ref"]:
        fail(f"{where}.ref must be a non-empty string")
    if raw["op"] not in VALID_PREDICATE_OPS:
        fail(f"{where}.op is unsupported")
    entry = {"ref": raw["ref"], "op": raw["op"]}
    if raw["op"] in _VALUE_OPS:
        if "value" not in raw:
            fail(f"{where} requires value for op {raw['op']!r}")
        entry["value"] = copy.deepcopy(raw["value"])
    elif "value" in raw:
        fail(f"{where} must not carry value for op {raw['op']!r}")
    return entry


def _predicate(raw, *, where):
    return normalize_predicate(raw, where=where, code="program.step_shape")


def _walk(value, *, where, refs, literals):
    """Collect references and string literals, rejecting anything that is not a declared reference."""
    if isinstance(value, dict):
        for key, item in value.items():
            _walk(item, where=f"{where}.{key}", refs=refs, literals=literals)
    elif isinstance(value, (list, tuple)):
        for position, item in enumerate(value):
            _walk(item, where=f"{where}[{position}]", refs=refs, literals=literals)
    elif isinstance(value, str):
        if "$" not in value:
            literals.append((where, value))
            return
        if PARAM_REF_RE.fullmatch(value) is None and STEP_REF_RE.fullmatch(value) is None:
            _fail("program.bad_reference", f"{where} {value!r} is not a declared reference")
        refs.append((where, value))
    elif isinstance(value, (int, float, bool)):
        literals.append((where, value))


def _control_targets(entry):
    where = f"steps[{entry['index']}]"
    for position, case in enumerate(entry.get("cases", [])):
        yield f"{where}.cases[{position}].goto", case["goto"]
    if "default_goto" in entry:
        yield f"{where}.default_goto", entry["default_goto"]
    for position, target in enumerate(entry.get("body", [])):
        yield f"{where}.body[{position}]", target
    if "on_failure" in entry:
        yield f"{where}.on_failure", entry["on_failure"]


def _step_id(raw, *, where, label):
    if not isinstance(raw, str) or not raw:
        _fail("program.step_shape", f"{where}.{label} must be a step id")
    return raw


def validate_program(raw, caps, *, skills=None, witness_requirements=None, forbidden_literals=None):
    """Validate and normalize a bounded task program.

    Raises ProgramError carrying one of CHECKS. Data references must point at an
    earlier step, control edges at a later step, so a program cannot loop forever
    or read a result it has not produced. Returns the normalized program with a
    content digest; a digest supplied by the caller is recomputed, so a stored
    program revalidates against the same capability and skill snapshot.
    """
    if not isinstance(raw, dict) or not set(raw) <= _TOP_FIELDS:
        _fail("program.schema", "program must be an object with schema_version, program_id and steps")
    if not _is_int(raw.get("schema_version")) or raw["schema_version"] != SCHEMA_VERSION:
        _fail("program.schema", f"schema_version must be {SCHEMA_VERSION}")
    program_id = raw.get("program_id")
    if not isinstance(program_id, str) or PROGRAM_ID_RE.fullmatch(program_id) is None:
        _fail("program.schema", "program_id must match [a-z][a-z0-9_-]{1,63}")
    params = _params(raw.get("params", {}))
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        _fail("program.schema", "steps must be a non-empty list")

    steps, index_of = [], {}
    for position, step in enumerate(steps_raw):
        where = f"steps[{position}]"
        if not isinstance(step, dict):
            _fail("program.step_shape", f"{where} must be an object")
        kind = step.get("kind")
        if kind not in STEP_KINDS:
            _fail("program.step_shape", f"{where}.kind {kind!r} must be one of {STEP_KINDS}")
        if not _STEP_REQUIRED[kind] <= set(step) <= _STEP_FIELDS[kind]:
            _fail("program.step_shape", f"{where} has missing or unsupported fields for kind {kind!r}")
        step_id = step.get("id")
        if not isinstance(step_id, str) or STEP_ID_RE.fullmatch(step_id) is None:
            _fail("program.step_shape", f"{where}.id {step_id!r} is invalid")
        if step_id in index_of:
            _fail("program.step_shape", f"{where}.id {step_id!r} is duplicated")
        index_of[step_id] = position
        entry = {key: copy.deepcopy(value) for key, value in step.items()}
        entry["index"] = position
        if "args" in entry and not isinstance(entry["args"], dict):
            _fail("program.step_shape", f"{where}.args must be an object")
        if "evidence_required" in entry:
            evidence = entry["evidence_required"]
            if (not isinstance(evidence, list) or any(not isinstance(v, str) or not v for v in evidence)
                    or len(evidence) != len(set(evidence))):
                _fail("program.step_shape", f"{where}.evidence_required must be a list of unique non-empty strings")
        if "when" in entry:
            entry["when"] = _predicate(entry["when"], where=f"{where}.when")
        if "on_failure" in entry:
            _step_id(entry["on_failure"], where=where, label="on_failure")
        if "default_goto" in entry:
            _step_id(entry["default_goto"], where=where, label="default_goto")
        if kind == "branch":
            cases = entry.get("cases")
            if not isinstance(cases, list) or not cases:
                _fail("program.step_shape", f"{where}.cases must be a non-empty list")
            normalized_cases = []
            for case_position, case in enumerate(cases):
                case_where = f"{where}.cases[{case_position}]"
                if not isinstance(case, dict) or not set(case) <= {"when", "goto"} or "goto" not in case:
                    _fail("program.step_shape", f"{case_where} must be an object with when and goto")
                _step_id(case["goto"], where=case_where, label="goto")
                normalized_cases.append({
                    "when": _predicate(case.get("when"), where=f"{case_where}.when"),
                    "goto": case["goto"],
                })
            entry["cases"] = normalized_cases
        if kind == "loop":
            body = entry.get("body")
            if (not isinstance(body, list) or not body
                    or any(not isinstance(v, str) or not v for v in body) or len(body) != len(set(body))):
                _fail("program.step_shape", f"{where}.body must be a non-empty list of unique step ids")
        steps.append(entry)

    if len(steps) > MAX_STEPS:
        _fail("program.step_limit", f"program declares {len(steps)} steps, the limit is {MAX_STEPS}")

    for entry in steps:
        where = f"steps[{entry['index']}]"
        refs, literals = [], []
        _walk(entry.get("args", {}), where=f"{where}.args", refs=refs, literals=literals)
        if "when" in entry:
            _walk(entry["when"], where=f"{where}.when", refs=refs, literals=literals)
        for case_position, case in enumerate(entry.get("cases", [])):
            _walk(case["when"], where=f"{where}.cases[{case_position}].when", refs=refs, literals=literals)
        entry["_literals"] = literals
        for ref_where, value in refs:
            param = PARAM_REF_RE.fullmatch(value)
            if param is not None:
                if param.group(1) not in params:
                    _fail("program.bad_reference", f"{ref_where} references undeclared param {param.group(1)!r}")
                continue
            referenced = STEP_REF_RE.fullmatch(value).group(1)
            if referenced not in index_of:
                _fail("program.bad_reference", f"{ref_where} references unknown step {referenced!r}")
            if index_of[referenced] >= entry["index"]:
                _fail("program.bad_reference", f"{ref_where} must reference an earlier step, not {referenced!r}")
        for target_where, target in _control_targets(entry):
            if target not in index_of:
                _fail("program.bad_reference", f"{target_where} points at unknown step {target!r}")
            if index_of[target] <= entry["index"]:
                _fail("program.bad_reference", f"{target_where} must point at a later step, not {target!r}")

    caps = caps if isinstance(caps, dict) else {}
    published = {skill["id"]: skill for skill in (skills or ())
                 if isinstance(skill, dict) and isinstance(skill.get("id"), str)}
    for entry in steps:
        where = f"steps[{entry['index']}]"
        if entry["kind"] == "tool":
            tool = entry["tool"]
            if not isinstance(tool, str) or TOOL_ID_RE.fullmatch(tool) is None or tool not in caps:
                _fail("program.unregistered_tool", f"{where}.tool {tool!r} is not a registered capability")
            declared = _declared_effect(caps[tool])
            if not _known_effect(declared):
                _fail("program.effect_exceeds_tool", f"{where} capability {tool!r} declares an unknown effect")
            if "effect" in entry:
                if not _known_effect(entry["effect"]):
                    _fail("program.effect_exceeds_tool", f"{where}.effect {entry['effect']!r} is invalid")
                if entry["effect"] != declared:
                    _fail("program.effect_exceeds_tool",
                          f"{where}.effect {entry['effect']!r} does not match the declared effect {declared!r}")
            entry["effect"] = declared
        elif entry["kind"] == "skill":
            skill_id = entry["skill"]
            if not isinstance(skill_id, str) or SKILL_ID_RE.fullmatch(skill_id) is None or skill_id not in published:
                _fail("program.unregistered_skill", f"{where}.skill {skill_id!r} is not a published skill")
            skill = published[skill_id]
            version, digest = skill.get("version"), skill.get("digest")
            if (not isinstance(version, str) or not 1 <= len(version.strip()) <= 32
                    or not isinstance(digest, str) or _SKILL_DIGEST_RE.fullmatch(digest) is None):
                _fail("program.unregistered_skill",
                      f"{where}.skill {skill_id!r} has no valid published version and digest")
            for field in ("version", "digest"):
                if field in entry and entry[field] != skill.get(field):
                    _fail("program.unregistered_skill",
                          f"{where}.{field} does not match the published skill {skill_id!r}")
                # Inputs may omit pins, but the normalized executable artifact must
                # bind the exact published implementation used during validation.
                entry[field] = skill[field]
            atomic = skill.get("atomic_tools")
            if not isinstance(atomic, list) or not atomic:
                _fail("program.unregistered_skill", f"{where}.skill {skill_id!r} declares no atomic tools")
            effects = []
            for tool in atomic:
                if not isinstance(tool, str) or tool not in caps:
                    _fail("program.unregistered_skill",
                          f"{where}.skill {skill_id!r} binds the unregistered tool {tool!r}")
                effect = _declared_effect(caps[tool])
                if not _known_effect(effect):
                    _fail("program.unregistered_skill",
                          f"{where}.skill {skill_id!r} binds {tool!r} with an unknown effect")
                effects.append(effect)
            strongest = max(effects, key=lambda effect: EFFECT_RANK[effect])
            if "effect" in entry:
                if not _known_effect(entry["effect"]):
                    _fail("program.effect_exceeds_tool", f"{where}.effect {entry['effect']!r} is invalid")
                if entry["effect"] != strongest:
                    _fail("program.effect_exceeds_tool",
                          f"{where}.effect {entry['effect']!r} does not match the skill effect {strongest!r}")
            entry["effect"] = strongest

    policy = witness_requirements if isinstance(witness_requirements, dict) else {}
    for entry in steps:
        if entry.get("effect") != MOTION_EFFECT:
            continue
        where = f"steps[{entry['index']}]"
        declared = list(entry.get("evidence_required") or [])
        if not declared:
            _fail("program.missing_witness", f"{where} moves the body and declares no independent witness")
        subjects = [entry.get("tool"), entry.get("skill")]
        if entry["kind"] == "skill":
            subjects.extend(published[entry["skill"]]["atomic_tools"])
        for subject in subjects:
            if isinstance(subject, str):
                for service in policy.get(subject, ()):
                    if service not in declared:
                        _fail("program.missing_witness", f"{where} must declare the required verifier {service!r}")

    for entry in steps:
        if entry["kind"] != "loop":
            continue
        where = f"steps[{entry['index']}]"
        iterations = entry.get("max_iterations")
        if not _is_int(iterations) or not 1 <= iterations <= MAX_LOOP_ITERATIONS:
            _fail("program.unbounded_loop",
                  f"{where}.max_iterations must be an integer within 1..{MAX_LOOP_ITERATIONS}")

    def body_closure(step_id):
        seen, stack = set(), [step_id]
        while stack:
            target = stack.pop()
            if target in seen or target not in index_of:
                continue
            seen.add(target)
            stack.extend(steps[index_of[target]].get("body") or [])
        return seen

    depth_of = {}

    def loop_depth(step_id):
        if step_id in depth_of:
            return depth_of[step_id]
        entry = steps[index_of[step_id]]
        depth_of[step_id] = 0
        if entry["kind"] != "loop":
            return 0
        inner = 0
        for target in body_closure(step_id):
            if steps[index_of[target]]["kind"] == "loop":
                inner = max(inner, loop_depth(target))
        depth_of[step_id] = 1 + inner
        return depth_of[step_id]

    for entry in steps:
        if entry["kind"] == "loop" and loop_depth(entry["id"]) > MAX_LOOP_NESTING:
            _fail("program.step_limit",
                  f"steps[{entry['index']}] nests loops deeper than {MAX_LOOP_NESTING}")

    forbidden = {str(value).strip().upper() for value in (forbidden_literals or ()) if str(value).strip()}
    if forbidden:
        for entry in steps:
            for where, literal in entry.get("_literals", []):
                if str(literal).strip().upper() in forbidden:
                    _fail("program.site_literal", f"{where} hardcodes the site entity {literal!r}")

    normalized = {
        "schema_version": SCHEMA_VERSION,
        "program_id": program_id,
        "params": params,
        "steps": [{key: value for key, value in entry.items() if key not in ("_literals", "index")}
                  for entry in steps],
    }
    normalized["digest"] = canonical_digest(normalized)
    return normalized
