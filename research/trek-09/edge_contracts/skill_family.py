"""Bounded request templates for taught workflows (SDD-103).

Only standard library and public edge contracts. A family supplies a plan, while
the task owner retains authorization, current observations and effect receipts.
"""
import copy
from functools import lru_cache
import json
import math
import re
from string import Formatter

from edge_contracts.descriptor import binding, validate_instance
from edge_contracts.skill_effect import nonphysical_tool
from edge_contracts.skill_catalog import (
    catalog_binding, load_catalog, require_current_scope, validate_catalog,
    validate_catalog_scope, validate_pin,
)


SLOT_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")


def _parts(template):
    parts = list(Formatter().parse(template))
    if any(spec or conversion or (name is not None and not SLOT_NAME.fullmatch(name))
           for _, name, spec, conversion in parts):
        raise ValueError("skill.family_invalid_template")
    return parts


def _references(value):
    if isinstance(value, str) and value.startswith("$arg."):
        return {value[5:]}
    if isinstance(value, dict):
        return set().union(*(_references(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_references(v) for v in value))
    return set()


def validate_family(raw, skill):
    required = {"templates", "slots", "tool_bindings"}
    if not isinstance(raw, dict) or not required <= set(raw) <= required | {"acceptance_goal", "entity_catalog"}:
        raise ValueError("skill.family_invalid_fields")
    templates, slots, pins = (raw[k] for k in ("templates", "slots", "tool_bindings"))
    if not isinstance(slots, dict) or len(slots) > 8:
        raise ValueError("skill.family_invalid_slots")
    if "entity_catalog" in raw:
        validate_pin(raw["entity_catalog"], slots)
    if not slots and ("entity_catalog" not in raw or not isinstance(templates, list) or len(templates) != 1):
        raise ValueError("skill.family_requires_exact_request")
    for name, values in slots.items():
        if (not isinstance(name, str) or not SLOT_NAME.fullmatch(name)
                or not isinstance(values, dict) or not 1 <= len(values) <= 64):
            raise ValueError("skill.family_invalid_slot")
        for alias, value in values.items():
            if (not isinstance(alias, str) or not alias.strip() or alias != alias.strip()
                    or len(alias) > 64 or any(ord(c) < 32 or c in "{}" for c in alias)):
                raise ValueError("skill.family_invalid_alias")
            if (type(value) not in (str, int, float, bool)
                    or isinstance(value, str) and (len(value) > 256 or value.startswith("$arg."))
                    or type(value) is int and abs(value) > (1 << 53) - 1
                    or type(value) is float and not math.isfinite(value)):
                raise ValueError("skill.family_invalid_value")
    if (not isinstance(templates, list) or not 1 <= len(templates) <= 16
            or any(not isinstance(t, str) or not 1 <= len(t) <= 512 or t != t.strip() for t in templates)
            or len(set(templates)) != len(templates)):
        raise ValueError("skill.family_invalid_templates")
    for template in templates:
        parts = _parts(template)
        if {name for _, name, _, _ in parts if name is not None} != set(slots):
            raise ValueError("skill.family_template_slots")
        if not "".join(literal for literal, _, _, _ in parts).strip():
            raise ValueError("skill.family_requires_named_request")
        previous = None
        for literal, name, _, _ in parts:
            if previous is not None and name is not None:
                if not literal or any(literal in alias for alias in slots[previous]):
                    raise ValueError("skill.family_ambiguous_separator")
            previous = name
    if (not isinstance(pins, dict) or set(pins) != set(skill["atomic_tools"])
            or any(not isinstance(v, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", v) for v in pins.values())):
        raise ValueError("skill.family_invalid_bindings")
    stages = skill["stages"]
    if (len(stages) > 16 or skill.get("site_thresholds") or skill.get("goals")
            or skill.get("repeat_request") or set(pins) != {s["primitive"] for s in stages}):
        raise ValueError("skill.family_requires_plain_plan")
    refs = set()
    for stage in stages:
        if (set(stage) - {"stage_id", "primitive", "effect", "args"}
                or stage["effect"] not in ("read", "idempotent")):
            raise ValueError("skill.family_requires_plain_stages")
        refs.update(_references(stage["args"]))
    if refs != set(slots):
        raise ValueError("skill.family_argument_slots")
    json.dumps(stages, allow_nan=False)
    if "acceptance_goal" in raw:
        validate_goal_template(raw["acceptance_goal"], slots, len(stages))
    return copy.deepcopy(raw)


def compile_family(family):
    """Compile once per active snapshot. Keep the standalone API for offline callers."""
    result = []
    for template in family["templates"]:
        seen, pattern = set(), []
        for literal, name, _, _ in _parts(template):
            pattern.append(re.escape(literal))
            if name is None:
                continue
            if name in seen:
                pattern.append(f"(?P={name})")
            else:
                values = family["slots"][name]
                options = "|".join(re.escape(v) for v in sorted(values, key=lambda v: (-len(v), v)))
                pattern.append(f"(?P<{name}>{options})")
                seen.add(name)
        result.append(re.compile("".join(pattern)))
    return tuple(result)


@lru_cache(maxsize=128)
def _compiled(encoded):
    return compile_family(json.loads(encoded))


def bind_request(family, text, *, patterns=None):
    if not isinstance(text, str) or len(text) > 512:
        return None
    matched = None
    if patterns is None:
        patterns = _compiled(json.dumps(family, sort_keys=True, ensure_ascii=False))
    for pattern in patterns:
        found = pattern.fullmatch(text.strip())
        if found is None:
            continue
        values = {k: family["slots"][k][v] for k, v in found.groupdict().items()}
        if matched is not None and json.dumps(values, sort_keys=True) != json.dumps(matched, sort_keys=True):
            raise ValueError("skill.family_ambiguous_arguments")
        matched = values
    return matched


def _substitute(value, slots):
    if isinstance(value, str) and value.startswith("$arg."):
        return copy.deepcopy(slots[value[5:]])
    if isinstance(value, dict):
        return {k: _substitute(v, slots) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, slots) for v in value]
    return copy.deepcopy(value)


def expand_steps(skill, slots):
    return [{"tool": stage["primitive"], "args": _substitute(stage["args"], slots)}
            for stage in skill["stages"]]


def _slot_variants(domains):
    """Linear witnesses suffice only for independently constrained scalar leaves."""
    defaults = {name: next(iter(values.values())) for name, values in domains.items()}
    yield defaults
    for name, values in domains.items():
        for value in values.values():
            yield {**defaults, name: value}


def _normalize_goal(goal):
    # Local import avoids the skill_workflow -> skill_family -> acceptance cycle.
    from edge_contracts.task_acceptance import SERVICE, validate_request

    request = {"operation_id": "family-probe/acceptance", "task_id": "family-probe",
               "task": {"id": "family-probe"}, "steps": [], "world_state": {}, "goal": goal,
               "service": SERVICE, "plugin_id": SERVICE, "plugin_version": "0"}
    return validate_request(request)["goal"]


def validate_goal_template(goal, domains, step_count):
    """Check the complete goal template without changing references or witness scope."""
    from edge_contracts.task_acceptance import STEP_REF_RE

    def inspect(value, path=()):
        if isinstance(value, dict):
            for key, item in value.items():
                inspect(item, (*path, key))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                inspect(item, (*path, index))
        elif isinstance(value, str):
            if "$arg." in value:
                name = value[5:] if value.startswith("$arg.") else ""
                if (len(path) != 3 or path[0] != "predicates" or type(path[1]) is not int
                        or path[2] != "value" or name not in domains):
                    raise ValueError("skill.family_invalid_goal_slot")
                if any(isinstance(v, str) and v.startswith("$") for v in domains[name].values()):
                    raise ValueError("skill.family_dynamic_goal_reference")
                op = goal["predicates"][path[1]].get("op")
                values = domains[name].values()
                if ((op in ("lt", "le", "gt", "ge") and any(type(v) not in (int, float) for v in values))
                        or (op in ("in", "not_in") and any(not isinstance(v, str) for v in values))):
                    raise ValueError("skill.family_incomparable_goal_domain")
            match = STEP_REF_RE.fullmatch(value)
            if match and match[1] not in {f"s{i}" for i in range(1, step_count + 1)}:
                raise ValueError("skill.family_unknown_goal_step")

    inspect(goal)
    for slots in _slot_variants(domains):
        normalized = _normalize_goal(_substitute(goal, slots))
        if (not normalized["predicates"] and not normalized["witness"]
                and not normalized["operator_confirmation"]["required"]):
            raise ValueError("skill.family_empty_acceptance_goal")
        if any(row["step"] not in {f"s{i}" for i in range(1, step_count + 1)}
               for row in normalized["witness"]):
            raise ValueError("skill.family_unknown_goal_step")


def expand_goal(skill, slots):
    """Return a fresh normalized acceptance goal, never a demonstration verdict."""
    template = skill["request_family"].get("acceptance_goal")
    return None if template is None else _normalize_goal(_substitute(template, slots))


def _independent_schema(schema, value):
    """Reject whole-container alternatives whose validity depends on slot combinations."""
    if not isinstance(schema, dict):
        raise ValueError("skill.family_invalid_parameter_schema")
    if isinstance(value, (dict, list)) and _references(value) and {"enum", "const"} & set(schema):
        raise ValueError("skill.family_combined_parameter_constraint")
    if isinstance(value, dict):
        for key, child in value.items():
            if key in schema.get("properties", {}):
                _independent_schema(schema["properties"][key], child)
    elif isinstance(value, list) and "items" in schema:
        for child in value:
            _independent_schema(schema["items"], child)


def validate_step_arguments(cap, args):
    """Validate the scalar ordinary-plan contract and any provider schema together."""
    parameters = cap.get("parameters")
    if not isinstance(parameters, dict) or not isinstance(args, dict) or set(args) != set(parameters):
        raise ValueError("skill.family_parameter_shape")
    for name, kind in parameters.items():
        value = args[name]
        if not ((kind == "string" and isinstance(value, str))
                or (kind == "boolean" and type(value) is bool)
                or (kind in ("number", "integer") and type(value) in (int, float)
                    and (kind != "integer" or type(value) is int) and math.isfinite(value))):
            raise ValueError(f"skill.family_parameter_type:{name}")
    if cap.get("_parameter_schema"):
        validate_instance(cap["_parameter_schema"], args)


def validate_family_domain(skill, caps, *, catalog=None):
    """Prove all declared values against independent constraints in linear work.

    Full-container enum/const constraints with dynamic descendants are refused;
    sampling their Cartesian product would not establish the declared domain.
    """
    validate_catalog_scope(skill, catalog=catalog)
    if dependency_errors(skill, caps):
        raise ValueError("skill.family_dependency_changed")
    for stage in skill["stages"]:
        schema = caps[stage["primitive"]].get("_parameter_schema")
        if schema:
            _independent_schema(schema, stage["args"])
    for slots in _slot_variants(skill["request_family"]["slots"]):
        for step in expand_steps(skill, slots):
            validate_step_arguments(caps[step["tool"]], step["args"])
    if "acceptance_goal" in skill["request_family"]:
        validate_goal_template(skill["request_family"]["acceptance_goal"],
                               skill["request_family"]["slots"], len(skill["stages"]))


def dependency_errors(skill, caps):
    problems = []
    for stage in skill["stages"]:
        tool = stage["primitive"]
        cap = caps.get(tool)
        if (not cap or cap.get("id") != tool or cap.get("effect") != stage["effect"]
                or "entity_catalog" in skill["request_family"] and not nonphysical_tool(cap)
                or "_physical" in cap or cap.get("verbatim_argument") or cap.get("draining")
                or "_soft" in cap and (not isinstance(cap["_soft"], dict) or not cap["_soft"].get("binding"))
                or binding(cap) != skill["request_family"]["tool_bindings"][tool]
                or cap.get("status") in ("draining", "unavailable", "offline")
                or cap.get("_soft", {}).get("lifecycle") == "draining"):
            problems.append(tool)
    return sorted(set(problems))


def match_family_skill(text, caps, skills, *, catalog=None):
    candidates = []
    for skill in skills:
        if "request_family" not in skill:
            continue
        args = bind_request(skill["request_family"], text)
        if args is not None:
            candidates.append((skill, args))
    return resolve_matches(candidates, caps, text=text, catalog=catalog)


def resolve_matches(candidates, caps, *, text, catalog=None):
    """Apply the same admission to exhaustive and indexed full matches."""
    if not candidates:
        return None
    if len(candidates) != 1:
        raise ValueError("skill.family_ambiguous")
    skill, args = candidates[0]
    if "site_policy_digest" in skill:
        raise ValueError("skill.family_site_policy_changed")
    validate_catalog_scope(skill, catalog=catalog, text=text, bound=args)
    steps = expand_steps(skill, args)
    if caps is not None:
        if dependency_errors(skill, caps):
            raise ValueError("skill.family_dependency_changed")
        for step in steps:
            validate_step_arguments(caps[step["tool"]], step["args"])
    metadata = {**{k: skill[k] for k in ("id", "version", "digest", "name")}, "rule": "request_family"}
    if "entity_catalog" in skill["request_family"]:
        metadata["entity_catalog"] = copy.deepcopy(skill["request_family"]["entity_catalog"])
    goal = expand_goal(skill, args)
    if goal is not None:
        metadata["acceptance_goal"] = goal
    return {
        "provider": f"skill/{skill['id']}@{skill['version']}",
        "skill": metadata,
        "steps": steps,
    }
