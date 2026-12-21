"""SDD-105. The deployment owner supplies the entity directory, never a request.

A plan may only narrow a trusted alias table. The directory also names the
tool argument and observable output for each entity, so a misbound value
cannot serve as its own oracle merely by appearing in the acceptance goal.
"""
import hashlib
import json
import math
import os
import re

_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_TOOL = re.compile(r"[a-zA-Z0-9_.-]{1,96}")
_FIELD = re.compile(r"[a-zA-Z0-9_-]{1,96}")
_MAX_BYTES = 1 << 20


def _valid(pattern, name):
    return isinstance(name, str) and pattern.fullmatch(name) is not None


def _revision(value):
    return isinstance(value, str) and 1 <= len(value) <= 128 and value.strip() == value and value.isprintable()


def _scalar(value):
    return (type(value) is bool or type(value) is int and abs(value) < 1 << 53
            or type(value) is float and math.isfinite(value)
            or isinstance(value, str) and len(value) <= 256 and not value.startswith("$"))


def _same(left, right):
    return type(left) is type(right) and left == right


def _digest(catalog):
    encoded = json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def validate_catalog(catalog):
    required = {"revision", "entities", "parameters"}
    if (not isinstance(catalog, dict) or not required <= set(catalog) <= required | {"coalescible"}
            or not _revision(catalog["revision"])):
        raise ValueError("skill.catalog_invalid")
    entities, parameters = catalog["entities"], catalog["parameters"]
    if not isinstance(entities, dict) or not isinstance(parameters, dict) or not parameters:
        raise ValueError("skill.catalog_invalid")
    for name, aliases in entities.items():
        if not _valid(_NAME, name) or not isinstance(aliases, dict) or not aliases:
            raise ValueError("skill.catalog_invalid_entity")
        for alias, value in aliases.items():
            if (not isinstance(alias, str) or not 1 <= len(alias) <= 64 or alias.strip() != alias
                    or not alias.isprintable() or "{" in alias or "}" in alias or not _scalar(value)):
                raise ValueError("skill.catalog_invalid_alias")
    for tool, rules in parameters.items():
        if not _valid(_TOOL, tool) or not isinstance(rules, dict):
            raise ValueError("skill.catalog_invalid_tool")
        for field, rule in rules.items():
            if not _valid(_FIELD, field) or not isinstance(rule, dict):
                raise ValueError("skill.catalog_invalid_parameter")
            if set(rule) == {"const"} and _scalar(rule["const"]):
                continue
            if (set(rule) not in ({"entity"}, {"entity", "output"})
                    or not _valid(_NAME, rule["entity"]) or rule["entity"] not in entities
                    or "output" in rule and not _valid(_FIELD, rule["output"])):
                raise ValueError("skill.catalog_invalid_parameter")
    allowed = catalog.get("coalescible", [])
    if (not isinstance(allowed, list) or any(not isinstance(t, str) or t not in parameters for t in allowed)
            or len(allowed) != len(set(allowed))):
        raise ValueError("skill.catalog_invalid_coalescible")
    return catalog


def distinct_object(pairs):
    """JSON object_pairs_hook for declarative skill files and authorities."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("skill.catalog_duplicate_key")
        result[key] = value
    return result


def load_catalog(path=None):
    """Reread the independent authority at each check, including in-place changes."""
    path = path if path is not None else os.getenv("EDGE_SKILL_ENTITY_CATALOG")
    if not path:
        raise ValueError("skill.catalog_required")
    try:
        with open(path, "rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise ValueError("skill.catalog_too_large")
        return validate_catalog(json.loads(data.decode("utf-8"), object_pairs_hook=distinct_object))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("skill.catalog_unavailable") from exc


def validate_pin(pin, slots):
    if (not isinstance(pin, dict) or set(pin) != {"revision", "digest", "slots"}
            or not _revision(pin["revision"]) or not isinstance(pin["digest"], str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin["digest"])
            or not isinstance(pin["slots"], dict) or set(pin["slots"]) != set(slots)
            or any(not _valid(_NAME, k) or not _valid(_NAME, v) for k, v in pin["slots"].items())
            or len(set(pin["slots"].values())) != len(slots)):
        raise ValueError("skill.catalog_invalid_binding")


def catalog_binding(catalog, slots):
    """Bind slots to distinct entity namespaces. No path or authority comes from a skill."""
    validate_catalog(catalog)
    if not isinstance(slots, dict) or any(not _valid(_NAME, e) or e not in catalog["entities"]
                                          for e in slots.values()):
        raise ValueError("skill.catalog_invalid_binding")
    pin = {"revision": catalog["revision"], "digest": _digest(catalog), "slots": dict(slots)}
    validate_pin(pin, slots)
    return pin


def _check_pin(pin, catalog):
    if pin["revision"] != catalog["revision"] or pin["digest"] != _digest(catalog):
        raise ValueError("skill.catalog_changed")


def require_current_scope(step):
    """Only for unissued steps. Already-issued operations must be reconciled by ID."""
    metadata = step.get("skill") or {}
    if "entity_catalog" in metadata:
        pin = metadata["entity_catalog"]
        validate_pin(pin, pin.get("slots", {}) if isinstance(pin, dict) else {})
        _check_pin(pin, load_catalog())


def request_template(text, entities):
    """Recover every declared entity from the request, independently of the skill."""
    if (not isinstance(text, str) or len(text) > 512 or not text.isprintable()
            or "{" in text or "}" in text):
        raise ValueError("skill.catalog_invalid_request")
    spans = []
    for entity, aliases in entities.items():
        for alias in aliases:
            start = text.find(alias)
            while start != -1:
                end = start + len(alias)
                # Never resolve D1 inside D10, even if D10 is not registered.
                left = text[start - 1:start] if start else ""
                right = text[end:end + 1]
                if not (re.fullmatch(r"[A-Za-z0-9_]{2}", left + alias[0])
                        or re.fullmatch(r"[A-Za-z0-9_]{2}", alias[-1] + right)):
                    spans.append((start, end, entity, alias))
                start = text.find(alias, start + 1)
    cursor = 0
    parts, mentions = [], {}
    for start, end, entity, alias in sorted(spans):
        if start < cursor or entity in mentions:
            raise ValueError("skill.catalog_ambiguous_entity")
        parts.extend([text[cursor:start], "{" + entity + "}"])
        mentions[entity] = alias
        cursor = end
    return "".join(parts) + text[cursor:], mentions


def validate_catalog_scope(skill, *, catalog=None, text=None, bound=None):
    family = skill["request_family"]
    if "entity_catalog" not in family:
        if "induction" in skill.get("consolidation_provenance", {}):
            raise ValueError("skill.catalog_required")
        return  # Existing SDD-103 declarations have no learned catalog binding.
    pin = family["entity_catalog"]
    validate_pin(pin, family["slots"])
    trusted = load_catalog() if catalog is None else validate_catalog(catalog)
    _check_pin(pin, trusted)
    if text is not None:
        _, mentions = request_template(text.strip(), trusted["entities"])
        if set(mentions) != set(pin["slots"].values()) or not isinstance(bound, dict):
            raise ValueError("skill.catalog_unaccounted_entity")
        for slot, entity in pin["slots"].items():
            target = trusted["entities"][entity][mentions[entity]]
            if slot not in bound or not _same(target, bound[slot]):
                raise ValueError("skill.catalog_entity_mismatch")
    for slot, entity in pin["slots"].items():
        aliases = trusted["entities"].get(entity, {})
        if any(alias not in aliases or not _same(aliases[alias], value)
               for alias, value in family["slots"][slot].items()):
            raise ValueError("skill.catalog_entity_mismatch")
    if "acceptance_goal" not in family:
        raise ValueError("skill.catalog_goal_required")
    predicates = family["acceptance_goal"].get("predicates", [])
    verified = set()
    for i, stage in enumerate(skill["stages"], 1):
        rules = trusted["parameters"].get(stage["primitive"])
        if rules is None or set(stage["args"]) != set(rules):
            raise ValueError("skill.catalog_parameter_mismatch")
        for field, rule in rules.items():
            arg = stage["args"][field]
            if "const" in rule:
                if not _same(arg, rule["const"]):
                    raise ValueError("skill.catalog_constant_mismatch")
                continue
            slot = arg[5:] if isinstance(arg, str) and arg.startswith("$arg.") else None
            if pin["slots"].get(slot) != rule["entity"]:
                raise ValueError("skill.catalog_parameter_mismatch")
            if "output" in rule:
                ref = f"$steps.s{i}.output.{rule['output']}"
                if not any(p.get("ref") == ref and p.get("op") == "eq" and p.get("value") == arg
                           for p in predicates):
                    raise ValueError("skill.catalog_goal_mismatch")
                verified.add(slot)
    if verified != set(pin["slots"]):
        raise ValueError("skill.catalog_unverified_target")
