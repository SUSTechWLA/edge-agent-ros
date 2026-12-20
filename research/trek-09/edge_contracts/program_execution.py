"""SDD-105 executable subset of SDD-104. No tool dispatch or persistent execution state.

The caller supplies the deployed snapshots and sends only proven receipts into
the iterator. Reconstructing an iterator over the same prefix is deterministic.
"""
from __future__ import annotations

import json
import math
import operator
import re

from edge_contracts import skill_family
from edge_contracts.descriptor import NAME, binding
from edge_contracts.skill_effect import nonphysical_tool
from edge_contracts.skill_workflow import canonical_digest
from edge_contracts.task_program import (
    MAX_STEPS, PARAM_REF_RE, STEP_REF_RE, ProgramError, validate_program,
)

VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
MAX_PARAMS = 8
_ORDER = {"lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge}


def scalar(value) -> bool:
    return (type(value) is bool or type(value) is int and abs(value) < 2**53
            or type(value) is float and math.isfinite(value)
            or isinstance(value, str) and len(value) <= 256)


def _member(value, domain) -> bool:
    # JSON booleans are not the numbers 0 and 1.
    return any(type(value) is type(option) and value == option for option in domain)


def _check_domain(spec):
    domain = spec.get("domain", [])
    kind = spec["type"]
    if (not 1 <= len(domain) <= 64 or "resolver" in spec or spec.get("model_fillable")
            or kind not in ("string", "number", "enum")
            or not all(scalar(value) for value in domain)
            or kind == "string" and not all(isinstance(v, str) for v in domain)
            or kind == "number" and not all(type(v) in (int, float) for v in domain)):
        raise ProgramError("program.parameter_domain", "expected a bounded string, number or enum")


def _roots(steps):
    owned = {name for step in steps for name in step.get("body", [])}
    return [step["id"] for step in steps if step["id"] not in owned]


def _check_layout(steps, costs):
    """Each body has one owner. Branches stay in a single lexical block."""
    by_id = {s["id"]: s for s in steps}
    order = []

    def visit(block):
        total = 0
        for name in block:
            if name in order:
                raise ProgramError("program.scope", "loop bodies overlap")
            order.append(name)
            step = by_id[name]
            targets = [case["goto"] for case in step.get("cases", [])]
            if "default_goto" in step:
                targets.append(step["default_goto"])
            if not set(targets) <= set(block):
                raise ProgramError("program.scope", "branch leaves or enters a loop")
            if step["kind"] == "loop":
                total += step["max_iterations"] * visit(step["body"])
            else:
                total += costs.get(name, 0)
        return total

    budget = visit(_roots(steps))
    if order != list(by_id):
        raise ProgramError("program.scope", "loop bodies must be contiguous in declaration order")
    if not 1 <= budget <= MAX_STEPS:
        raise ProgramError("program.step_limit", "expanded operation count exceeds the ledger budget")


def _check_inputs(step, params, *, cap=None, slots=None):
    """Check even unreachable known inputs before a provider sees the first action."""
    args = step.get("args", {})
    schema = cap["parameters"] if cap is not None else slots
    if set(args) != set(schema):
        raise ProgramError("program.arguments", "arguments do not match the descriptor")
    for key, value in args.items():
        if isinstance(value, str) and STEP_REF_RE.fullmatch(value):
            if cap is not None and cap["effect"] != "read":
                raise ProgramError("program.arguments", "write inputs require constants or closed domains")
            continue  # Rechecked against the actual verified output before dispatch.
        param = PARAM_REF_RE.fullmatch(value) if isinstance(value, str) else None
        for choice in params[param[1]]["domain"] if param else [value]:
            if not scalar(choice) or slots is not None and not _member(choice, slots[key].values()):
                raise ProgramError("program.arguments", "input exceeds the installed domain")
            if cap is not None:
                skill_family.validate_step_arguments({"parameters": {key: schema[key]}}, {key: choice})


def _bindings(program, caps, skills):
    published = {s["id"]: s for s in skills}
    tools, costs = set(), {}
    for step in program["steps"]:
        if "on_failure" in step or any(not NAME.fullmatch(s) for s in step.get("evidence_required", [])):
            raise ProgramError("program.unsupported", "unavailable failure edge or invalid verifier")
        conditions = [case["when"] for case in step.get("cases", [])]
        if "when" in step:
            conditions.append(step["when"])
        for pred in conditions:
            if not (PARAM_REF_RE.fullmatch(pred["ref"]) or STEP_REF_RE.fullmatch(pred["ref"])):
                raise ProgramError("program.bad_reference", "predicate requires a parameter or step output")
        if step["kind"] == "tool":
            key = step["tool"]
            _check_inputs(step, program["params"], cap=caps[key])
            tools.add(key)
            costs[step["id"]] = 1
        elif step["kind"] == "skill":
            child = published[step["skill"]]
            family = child.get("request_family")
            if (not family or "site_policy_digest" in child
                    or sum(other["id"] == child["id"] for other in skills) != 1):
                raise ProgramError("program.unsupported", "expected an installed family with all slots")
            _check_inputs(step, program["params"], slots=family["slots"])
            skill_family.validate_family_domain(child, caps)
            tools.update(child["atomic_tools"])
            costs[step["id"]] = len(child["stages"])
    _check_layout(program["steps"], costs)
    for key in tools:
        cap = caps[key]
        if (cap["id"] != key or not cap["version"] or not cap.get("endpoint")
                or not nonphysical_tool(cap) or cap.get("verbatim_argument")
                or cap.get("draining") or cap.get("status") in ("draining", "offline", "unavailable")
                or "_soft" in cap or "_physical" in cap or key in ("inspect", "status")):
            raise ProgramError("program.unsupported", "expected a commissioned non-physical HTTP tool")
    return {name: binding(caps[name]) for name in sorted(tools)}


def compile_package(version, raw, caps, *, skills=()):
    """Create or independently reconstruct the exact document approved at deployment."""
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ProgramError("program.schema", "invalid package version")
    try:
        skills = tuple(skills)
        program = validate_program(raw, caps, skills=skills)
        if len(program["params"]) > MAX_PARAMS:
            raise ProgramError("program.parameter_domain", "too many parameters")
        for spec in program["params"].values():
            _check_domain(spec)
        pins = _bindings(program, caps, skills)
        package = {"version": version, "program": program, "tool_bindings": pins}
        if len(json.dumps(package, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 131072:
            raise ProgramError("program.schema", "package exceeds 128 KiB")
        return package
    except ProgramError:
        raise
    except (TypeError, KeyError, ValueError, RecursionError, OverflowError) as exc:
        raise ProgramError("program.invalid_dependency", "invalid program, capability or family binding") from exc


def _resolve(value, params, outputs):
    if isinstance(value, list):
        return [_resolve(v, params, outputs) for v in value]
    if isinstance(value, dict):
        return {k: _resolve(v, params, outputs) for k, v in value.items()}
    if isinstance(value, str):
        if ref := PARAM_REF_RE.fullmatch(value):
            return params[ref[1]]
        if ref := STEP_REF_RE.fullmatch(value):
            result = outputs.get(ref[1])
            if not isinstance(result, dict) or ref[2] not in result or not scalar(result[ref[2]]):
                raise ProgramError("program.missing_output", "reference lacks a proven scalar value")
            return result[ref[2]]
    return value


def _holds(predicate, params, outputs):
    if predicate is None:
        return True
    left = _resolve(predicate["ref"], params, outputs)
    op = predicate["op"]
    right = _resolve(predicate.get("value"), params, outputs)
    if op in ("truthy", "falsy") and type(left) is bool:
        return left if op == "truthy" else not left
    if op in ("eq", "ne") and scalar(right):
        return _member(left, [right]) == (op == "eq")
    if op in ("in", "not_in") and isinstance(right, list) and all(scalar(v) for v in right):
        return _member(left, right) == (op == "in")
    if op in _ORDER and all(type(v) in (int, float) and scalar(v) for v in (left, right)):
        return _ORDER[op](left, right)
    raise ProgramError("program.predicate_type", "incompatible predicate operands")


def actions(package, params, caps, skills):
    """Yield one concrete atomic action, receiving its verified evidence via send()."""
    program = package["program"]
    if set(params) != set(program["params"]) or any(
            not _member(value, program["params"][key]["domain"]) for key, value in params.items()):
        raise ProgramError("program.parameter_domain", "submitted parameters are outside the installed domain")
    by_id = {s["id"]: s for s in program["steps"]}
    published = {s["id"]: s for s in skills}
    identity = {"program_id": program["program_id"], "version": package["version"],
                "digest": canonical_digest(package)}
    outputs = {}

    def clear(block):
        for name in block:
            outputs.pop(name, None)
            clear(by_id[name].get("body", []))

    def visit(block, iterations):
        pos = 0
        while pos < len(block):
            step = by_id[block[pos]]
            pos += 1
            if not _holds(step.get("when"), params, outputs):
                continue
            if step["kind"] == "branch":
                target = next((c["goto"] for c in step["cases"] if _holds(c["when"], params, outputs)),
                              step.get("default_goto"))
                if target is not None:
                    pos = block.index(target)
                continue
            if step["kind"] == "loop":
                for iteration in range(1, step["max_iterations"] + 1):
                    clear(step["body"])  # A skipped inner step cannot leak its previous iteration.
                    yield from visit(step["body"], iterations + [iteration])
                continue
            args = _resolve(step.get("args", {}), params, outputs)
            meta = {**identity, "step_id": step["id"], "iterations": iterations,
                    "evidence_required": step.get("evidence_required", [])}
            goal = None
            if step["kind"] == "skill":
                child = published[step["skill"]]
                domains = child["request_family"]["slots"]
                if any(not _member(value, domains[name].values()) for name, value in args.items()):
                    raise ProgramError("program.parameter_domain", "sub-skill arguments exceed published slots")
                expanded = skill_family.expand_steps(child, args)
                goal = skill_family.expand_goal(child, args)
                meta.update(skill_id=child["id"], skill_version=child["version"], skill_digest=child["digest"])
            else:
                expanded = [{"tool": step["tool"], "args": args}]
            for index, item in enumerate(expanded, 1):
                name = item["tool"]
                skill_family.validate_step_arguments(caps[name], item["args"])
                stage = {**meta, "stage": index}
                if goal is not None:
                    services = set(stage["evidence_required"])
                    for witness in goal["witness"]:
                        if witness["step"] == f"s{index}":
                            services.update(witness["services"])
                    stage["evidence_required"] = sorted(services)
                    if index == len(expanded):
                        stage["goal"] = goal
                evidence = yield {**item, "program": stage,
                                  "version": caps[name]["version"], "binding": package["tool_bindings"][name]}
            outputs[step["id"]] = evidence

    yield from visit(_roots(program["steps"]), [])
