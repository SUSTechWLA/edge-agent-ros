"""SDD-074: Pure standard-library declarative Skill Workflow contract & deterministic evaluator.

A Skill Workflow composes already-registered atomic tools into a fast, zero-LLM
deterministic workflow for high-frequency tasks (calibration, autonomous
exploration, semantic/topological navigation), while keeping every underlying
atomic tool fully exposed to the LLM for novel or composite natural-language
requests.
"""
import hashlib
import json
import math
from pathlib import Path
import re
import unicodedata

SCHEMA_VERSION = 1
SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
TOOL_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
WORKFLOW_KINDS = ("feedback_workflow", "direct_workflow")


def canonical_digest(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def normalize_text(text):
    return unicodedata.normalize("NFKC", str(text or "")).strip().rstrip("。.!！?？")


def validate_skill(raw, *, source_name="<memory>"):
    """Validate a raw skill manifest dict and return an immutable normalized copy with SHA-256 digest."""
    if not isinstance(raw, dict):
        raise ValueError(f"{source_name}: skill manifest must be a JSON object")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"{source_name}: unsupported schema_version {raw.get('schema_version')!r}")
    skill_id = raw.get("id")
    if not isinstance(skill_id, str) or not SKILL_ID_RE.fullmatch(skill_id):
        raise ValueError(f"{source_name}: invalid skill id {skill_id!r}")
    version = raw.get("version")
    if not isinstance(version, str) or not 1 <= len(version.strip()) <= 32:
        raise ValueError(f"{source_name}: invalid skill version {version!r}")
    name = raw.get("name")
    description = raw.get("description")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError(f"{source_name}: invalid skill name")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 400:
        raise ValueError(f"{source_name}: invalid skill description")
    kind = raw.get("workflow_kind")
    if kind not in WORKFLOW_KINDS:
        raise ValueError(f"{source_name}: unsupported workflow_kind {kind!r}")
    atomic_tools = raw.get("atomic_tools")
    if (not isinstance(atomic_tools, list) or not 1 <= len(atomic_tools) <= 32
            or any(not isinstance(t, str) or not TOOL_ID_RE.fullmatch(t) for t in atomic_tools)):
        raise ValueError(f"{source_name}: atomic_tools must be a non-empty list of valid tool ids")

    normalized = {
        "schema_version": SCHEMA_VERSION,
        "id": skill_id,
        "version": version.strip(),
        "name": name.strip(),
        "description": description.strip(),
        "workflow_kind": kind,
        "atomic_tools": list(dict.fromkeys(atomic_tools)),
    }

    if kind == "feedback_workflow":
        goals = raw.get("goals")
        if isinstance(raw.get("goal"), str) and not goals:
            goals = [raw["goal"]]
        if (not isinstance(goals, list) or not goals
                or any(not isinstance(g, str) or not g.strip() for g in goals)):
            raise ValueError(f"{source_name}: feedback_workflow requires non-empty goals list")
        priority = raw.get("priority")
        if not isinstance(priority, list) or not priority:
            raise ValueError(f"{source_name}: feedback_workflow requires non-empty priority rules")
        validated_rules = []
        for idx, rule in enumerate(priority):
            if not isinstance(rule, dict):
                raise ValueError(f"{source_name}: priority[{idx}] must be an object")
            tool = rule.get("tool")
            if not isinstance(tool, str) or tool not in normalized["atomic_tools"]:
                raise ValueError(f"{source_name}: priority[{idx}].tool {tool!r} must be listed in atomic_tools")
            rule_id = rule.get("rule") or f"{skill_id}.rule.{idx + 1}"
            if not isinstance(rule_id, str) or not 1 <= len(rule_id) <= 80:
                raise ValueError(f"{source_name}: invalid rule id at priority[{idx}]")
            entry = {
                "rule": rule_id,
                "tool": tool,
                "reason": str(rule.get("reason") or f"Skill {name.strip()} 确定性执行 {tool}")[:160],
            }
            if "when" in rule:
                if not isinstance(rule["when"], dict):
                    raise ValueError(f"{source_name}: priority[{idx}].when must be an object")
                entry["when"] = dict(rule["when"])
            if "arg_selector" in rule:
                sel = rule["arg_selector"]
                if (not isinstance(sel, dict) or not isinstance(sel.get("arg"), str)
                        or not isinstance(sel.get("source_tool"), str)
                        or not isinstance(sel.get("rows"), str)
                        or not isinstance(sel.get("field"), str)):
                    raise ValueError(f"{source_name}: invalid arg_selector at priority[{idx}]")
                ranking = sel.get("ranking", [])
                if not isinstance(ranking, list) or any(not isinstance(r, str) or ":" not in r for r in ranking):
                    raise ValueError(f"{source_name}: invalid ranking spec at priority[{idx}]")
                entry["arg_selector"] = {
                    "arg": sel["arg"],
                    "source_tool": sel["source_tool"],
                    "rows": sel["rows"],
                    "field": sel["field"],
                    "ranking": list(ranking),
                }
            validated_rules.append(entry)
        normalized["goals"] = [g.strip() for g in goals]
        normalized["priority"] = validated_rules
    else:
        patterns = raw.get("patterns")
        if not isinstance(patterns, list) or not patterns:
            raise ValueError(f"{source_name}: direct_workflow requires non-empty patterns list")
        validated_patterns = []
        for idx, pat in enumerate(patterns):
            if not isinstance(pat, dict):
                raise ValueError(f"{source_name}: patterns[{idx}] must be an object")
            tool = pat.get("tool")
            regex = pat.get("regex")
            if not isinstance(tool, str) or tool not in normalized["atomic_tools"]:
                raise ValueError(f"{source_name}: patterns[{idx}].tool must be in atomic_tools")
            if not isinstance(regex, str) or not regex:
                raise ValueError(f"{source_name}: patterns[{idx}].regex must be a non-empty string")
            re.compile(regex, re.I)  # validate syntax eagerly
            p_entry = {
                "rule": str(pat.get("rule") or f"{skill_id}.pat.{idx + 1}")[:80],
                "tool": tool,
                "regex": regex,
                "mode": "search" if pat.get("mode") == "search" else "fullmatch",
            }
            if isinstance(pat.get("arg_map"), dict):
                p_entry["arg_map"] = {str(k): str(v) for k, v in pat["arg_map"].items()}
            if isinstance(pat.get("default_args"), dict):
                p_entry["default_args"] = dict(pat["default_args"])
            if pat.get("pass_full_text_as"):
                p_entry["pass_full_text_as"] = str(pat["pass_full_text_as"])
            validated_patterns.append(p_entry)
        normalized["patterns"] = validated_patterns
        if isinstance(raw.get("compound_block_pattern"), str) and raw["compound_block_pattern"]:
            re.compile(raw["compound_block_pattern"], re.I)
            normalized["compound_block_pattern"] = raw["compound_block_pattern"]

    digest = canonical_digest(normalized)
    return {**normalized, "digest": digest, "source": str(source_name)}


def load_skills_from_dir(directory):
    """Load and validate all *.skill.json manifests from directory. Invalid files do not block valid skills."""
    root = Path(directory)
    skills = []
    errors = []
    if not root.is_dir():
        return skills, errors
    seen_ids = set()
    for path in sorted(root.glob("*.skill.json")):
        try:
            raw = json.loads(path.read_bytes().decode("utf-8"))
            skill = validate_skill(raw, source_name=path.name)
            if skill["id"] in seen_ids:
                raise ValueError(f"{path.name}: duplicate skill id {skill['id']!r}")
            seen_ids.add(skill["id"])
            skills.append(skill)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, re.error) as exc:
            errors.append({"file": path.name, "error": str(exc)[:240]})
    return skills, errors


def _rank_key(option, ranking_spec):
    key = []
    for item in ranking_spec:
        field, _, direction = item.partition(":")
        desc = direction.strip().lower() == "desc"
        val = option.get(field)
        if isinstance(val, bool):
            num = 1.0 if val else 0.0
            missing = 0
        elif isinstance(val, (int, float)) and math.isfinite(val):
            num = float(val)
            missing = 0
        else:
            num = 0.0
            missing = 1
        key.append((missing, -num if desc else num))
    return tuple(key)


def rank_view_options(options, allowed_refs, ranking_spec, *, field="ref"):
    """Deterministically select the best authorized option reference using declared ranking criteria."""
    allowed = list(allowed_refs or [])
    if not allowed:
        return None
    allowed_set = set(allowed)
    candidates = []
    for idx, opt in enumerate(options or []):
        if isinstance(opt, dict) and opt.get(field) in allowed_set:
            candidates.append((_rank_key(opt, ranking_spec), idx, opt[field]))
    if not candidates:
        return allowed[0]
    candidates.sort(key=lambda row: (row[0], row[1]))
    return candidates[0][2]


def _rule_when_matches(when, history, goals):
    if not when:
        return True
    if when.get("first_step_only") is True and len(history) != 0:
        return False
    if when.get("requires_history") is True and len(history) == 0:
        return False
    if isinstance(when.get("goals"), list):
        if not any(g in when["goals"] for g in goals):
            return False
    if isinstance(when.get("not_immediately_after"), list) and history:
        if history[-1].get("tool") in when["not_immediately_after"]:
            return False
    if when.get("after_motion_only") is True:
        if not (history and history[-1].get("physical_pin") and history[-1].get("status") == "SUCCEEDED"):
            return False
    return True


def _resolve_rule_args(tool_name, cap, rule, values_by_tool, history):
    params = cap.get("parameters") or {}
    if not params:
        return {}
    selector = rule.get("arg_selector")
    args = {}
    if selector:
        arg_name = selector["arg"]
        allowed_vals = (values_by_tool.get(tool_name) or {}).get(arg_name)
        if not allowed_vals:
            return None
        rows = []
        for step in reversed(history):
            if step.get("physical_pin"):
                break
            if step.get("tool") == selector["source_tool"] and step.get("status") == "SUCCEEDED":
                ev = step.get("evidence") or {}
                if isinstance(ev.get(selector["rows"]), list):
                    rows = ev[selector["rows"]]
                break
        picked = rank_view_options(rows, allowed_vals, selector.get("ranking") or [], field=selector["field"])
        if picked is None:
            return None
        args[arg_name] = picked
    for pname in params:
        if pname in args:
            continue
        allowed_vals = (values_by_tool.get(tool_name) or {}).get(pname)
        if isinstance(allowed_vals, list) and len(allowed_vals) == 1:
            args[pname] = allowed_vals[0]
        else:
            return None
    return args


def select_feedback_step(task, goals, tools, values_by_tool, history, skills, *, unmet=None):
    """Deterministically choose the next authorized feedback step using a registered Skill Workflow.

    Returns None whenever unmet requirements, multi-goal ambiguity, or an unhandled state
    occurs so the caller can fall back seamlessly to the LLM planner.
    """
    if unmet or len(goals) != 1 or not tools or not skills:
        return None
    goal_name = next(iter(goals))
    for skill in skills:
        if skill.get("workflow_kind") != "feedback_workflow":
            continue
        if goal_name not in skill.get("goals", ()):
            continue
        for rule in skill.get("priority", ()):
            tool_name = rule["tool"]
            if tool_name not in tools:
                continue
            if not _rule_when_matches(rule.get("when"), history, goals):
                continue
            args = _resolve_rule_args(tool_name, tools[tool_name], rule, values_by_tool, history)
            if args is None:
                continue
            return {
                "provider": f"skill/{skill['id']}@{skill['version']}",
                "skill": {
                    "id": skill["id"],
                    "version": skill["version"],
                    "digest": skill["digest"],
                    "name": skill["name"],
                    "rule": rule["rule"],
                },
                "goal": goal_name,
                "tool": tool_name,
                "args": args,
                "reason": rule["reason"],
            }
    return None


def match_direct_skill(text, caps, skills, *, fullmatch_only=False):
    """Match a direct Skill. With caps=None this identifies intent without admitting any tool."""
    raw_text = unicodedata.normalize("NFKC", str(text or "")).strip()
    req = normalize_text(raw_text)
    if not req or not skills:
        return None
    for skill in skills:
        if skill.get("workflow_kind") != "direct_workflow":
            continue
        if caps is not None and any(tool not in caps for tool in skill["atomic_tools"]):
            continue
        block_pat = skill.get("compound_block_pattern")
        if block_pat and (re.search(block_pat, raw_text, re.I) or re.search(block_pat, req, re.I)):
            continue
        for pat in skill.get("patterns", ()):
            regex = re.compile(pat["regex"], re.I)
            matched = regex.search(req) if pat.get("mode") == "search" and not fullmatch_only else regex.fullmatch(req)
            if not matched:
                continue
            tool = pat["tool"]
            args = dict(pat.get("default_args") or {})
            if pat.get("pass_full_text_as"):
                args[pat["pass_full_text_as"]] = req
            groups = matched.groupdict()
            for arg_name, group_name in (pat.get("arg_map") or {}).items():
                val = (groups.get(group_name) or "").strip()
                if val:
                    args[arg_name] = val
            if caps is not None and (not caps.get(tool) or set(args) != set(caps[tool].get("parameters") or {})):
                continue
            if any(isinstance(v, str) and not v.strip() for v in args.values()):
                continue
            return {
                "provider": f"skill/{skill['id']}@{skill['version']}",
                "skill": {
                    "id": skill["id"],
                    "version": skill["version"],
                    "digest": skill["digest"],
                    "name": skill["name"],
                    "rule": pat["rule"],
                },
                "steps": [{"tool": tool, "args": args}],
            }
    return None


def summarize_catalog(skills, caps, *, errors=None, enabled=True):
    """Produce a read-only JSON summary of registered Skills and their atomic-tool readiness."""
    rows = []
    cap_names = set(caps or ())
    for skill in skills:
        missing = [t for t in skill["atomic_tools"] if t not in cap_names]
        rows.append({
            "id": skill["id"],
            "version": skill["version"],
            "digest": skill["digest"],
            "name": skill["name"],
            "description": skill["description"],
            "workflow_kind": skill["workflow_kind"],
            "goals": list(skill.get("goals") or []),
            "atomic_tools": list(skill["atomic_tools"]),
            "ready": not missing,
            "missing_tools": missing,
            "source": skill.get("source"),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "enabled": bool(enabled),
        "skills": rows,
        "errors": list(errors or []),
    }
