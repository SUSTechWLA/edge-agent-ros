"""SDD-074: Pure standard-library declarative Skill Workflow contract & deterministic evaluator.

A Skill Workflow composes already-registered atomic tools into a fast, zero-LLM
deterministic workflow for high-frequency tasks (calibration, autonomous
exploration, semantic/topological navigation), while keeping every underlying
atomic tool fully exposed to the LLM for novel or composite natural-language
requests.
"""
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import unicodedata

from edge_contracts.descriptor import validate_instance
from edge_contracts.skill_catalog import distinct_object
from edge_contracts import skill_family

SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = (1, 2)
OUTCOME_SCHEMA = "edge.skill_outcome.v1"
SITE_POLICY_SCHEMA = "edge.site_policy.v1"
SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
TOOL_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
WORKFLOW_KINDS = ("feedback_workflow", "direct_workflow", "staged_workflow")
VALID_OUTCOME_VERDICTS = ("ok", "refused", "failed", "suspended")
VALID_STAGE_EFFECTS = ("read", "idempotent", "actuation")
VALID_PREDICATE_OPS = ("eq", "ne", "lt", "le", "gt", "ge", "in", "not_in", "truthy", "falsy")
FORBIDDEN_SAFETY_KEYS = frozenset({
    "watchdog_s",
    "safety_shield_watchdog_s",
    "geofence_veto",
    "geofence_radius_m",
    "require_stop_witness",
    "require_native_shield",
    "bypass_precheck",
    "bypass_verifier",
    "bypass_shield",
    "bypass_map_revision_check",
    "min_steppable_override",
    "allow_physical_hot_swap",
    "physical_override",
    "estop_override",
})


class SitePolicyViolation(ValueError):
    """Raised when a site overlay attempts to weaken Tier-0/Tier-1 safety invariants or fails core digest pinning."""


def canonical_digest(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def normalize_text(text):
    return unicodedata.normalize("NFKC", str(text or "")).strip().rstrip("。.!！?？")


def _validate_predicates(predicates, *, source_name, label):
    if not isinstance(predicates, list) or not predicates:
        raise ValueError(f"{source_name}: {label} requires a non-empty predicates list")
    cleaned = []
    for idx, pred in enumerate(predicates):
        if not isinstance(pred, dict):
            raise ValueError(f"{source_name}: {label}[{idx}] must be an object")
        metric = pred.get("metric")
        op = pred.get("op")
        if not isinstance(metric, str) or not metric.strip():
            raise ValueError(f"{source_name}: {label}[{idx}].metric must be a non-empty string")
        if op not in VALID_PREDICATE_OPS:
            raise ValueError(f"{source_name}: {label}[{idx}].op {op!r} is unsupported")
        entry = {"metric": metric.strip(), "op": op}
        if op not in ("truthy", "falsy"):
            if "value" not in pred:
                raise ValueError(f"{source_name}: {label}[{idx}] requires 'value' for op {op!r}")
            entry["value"] = copy.deepcopy(pred["value"])
        cleaned.append(entry)
    return cleaned


def _validate_staged_workflow(raw, normalized, *, source_name):
    stages = raw.get("stages")
    if not isinstance(stages, list) or not 1 <= len(stages) <= 32:
        raise ValueError(f"{source_name}: staged_workflow requires 1..32 stages")
    seen_stage_ids = set()
    validated_stages = []
    for idx, st in enumerate(stages):
        if not isinstance(st, dict):
            raise ValueError(f"{source_name}: stages[{idx}] must be an object")
        stage_id = st.get("stage_id")
        if not isinstance(stage_id, str) or not SKILL_ID_RE.fullmatch(stage_id):
            raise ValueError(f"{source_name}: stages[{idx}].stage_id {stage_id!r} is invalid")
        if stage_id in seen_stage_ids:
            raise ValueError(f"{source_name}: duplicate stage_id {stage_id!r}")
        seen_stage_ids.add(stage_id)
        primitive = st.get("primitive")
        if not isinstance(primitive, str) or primitive not in normalized["atomic_tools"]:
            raise ValueError(f"{source_name}: stages[{idx}].primitive {primitive!r} must be in atomic_tools")
        effect = st.get("effect", "read")
        if effect not in VALID_STAGE_EFFECTS:
            raise ValueError(f"{source_name}: stages[{idx}].effect {effect!r} is invalid")
        entry = {
            "stage_id": stage_id,
            "primitive": primitive,
            "effect": effect,
            "args": copy.deepcopy(st.get("args") or {}),
        }
        if not isinstance(entry["args"], dict):
            raise ValueError(f"{source_name}: stages[{idx}].args must be an object")
        if "precheck" in st and st["precheck"] is not None:
            pc = st["precheck"]
            if not isinstance(pc, dict):
                raise ValueError(f"{source_name}: stages[{idx}].precheck must be an object")
            entry["precheck"] = {
                "predicates": _validate_predicates(
                    pc.get("predicates"), source_name=source_name, label=f"stages[{idx}].precheck.predicates"
                ),
                "refusal_code": str(pc.get("refusal_code") or f"skill.{stage_id}.precheck_refused")[:96],
            }
        if "verifier" in st and st["verifier"] is not None:
            vf = st["verifier"]
            if not isinstance(vf, dict):
                raise ValueError(f"{source_name}: stages[{idx}].verifier must be an object")
            entry["verifier"] = {
                "predicates": _validate_predicates(
                    vf.get("predicates"), source_name=source_name, label=f"stages[{idx}].verifier.predicates"
                ),
                "failure_code": str(vf.get("failure_code") or f"skill.{stage_id}.verification_failed")[:96],
            }
        if "local_recovery" in st and st["local_recovery"] is not None:
            lr = st["local_recovery"]
            if not isinstance(lr, dict):
                raise ValueError(f"{source_name}: stages[{idx}].local_recovery must be an object")
            rtool = lr.get("tool")
            if not isinstance(rtool, str) or rtool not in normalized["atomic_tools"]:
                raise ValueError(f"{source_name}: stages[{idx}].local_recovery.tool must be in atomic_tools")
            max_retries = lr.get("max_retries", 1)
            if not isinstance(max_retries, int) or isinstance(max_retries, bool) or not 0 <= max_retries <= 5:
                raise ValueError(f"{source_name}: stages[{idx}].local_recovery.max_retries must be integer 0..5")
            rargs = lr.get("args") or {}
            if not isinstance(rargs, dict):
                raise ValueError(f"{source_name}: stages[{idx}].local_recovery.args must be an object")
            entry["local_recovery"] = {
                "tool": rtool,
                "args": copy.deepcopy(rargs),
                "max_retries": max_retries,
            }
        if "suspend_for_decision" in st and st["suspend_for_decision"] is not None:
            sd = st["suspend_for_decision"]
            if not isinstance(sd, dict):
                raise ValueError(f"{source_name}: stages[{idx}].suspend_for_decision must be an object")
            trig = _validate_predicates(
                sd.get("trigger") if isinstance(sd.get("trigger"), list) else ([sd["trigger"]] if isinstance(sd.get("trigger"), dict) else None),
                source_name=source_name,
                label=f"stages[{idx}].suspend_for_decision.trigger",
            )
            dfield = sd.get("decision_field")
            allowed = sd.get("allowed_options")
            fb_verdict = sd.get("fallback_verdict", "refused")
            if not isinstance(dfield, str) or not dfield.strip():
                raise ValueError(f"{source_name}: stages[{idx}].suspend_for_decision.decision_field invalid")
            if not isinstance(allowed, list) or not 2 <= len(allowed) <= 16:
                raise ValueError(f"{source_name}: stages[{idx}].suspend_for_decision.allowed_options requires 2..16 items")
            if fb_verdict not in ("refused", "failed"):
                raise ValueError(f"{source_name}: stages[{idx}].suspend_for_decision.fallback_verdict must be refused|failed")
            entry["suspend_for_decision"] = {
                "trigger": trig,
                "decision_field": dfield.strip(),
                "allowed_options": list(dict.fromkeys(allowed)),
                "fallback_verdict": fb_verdict,
                "fallback_code": str(sd.get("fallback_code") or f"skill.{stage_id}.decision_unavailable")[:96],
            }
        validated_stages.append(entry)
    normalized["stages"] = validated_stages
    if isinstance(raw.get("goals"), list) and raw["goals"]:
        normalized["goals"] = [str(g).strip() for g in raw["goals"] if str(g).strip()]
    if isinstance(raw.get("site_thresholds"), dict):
        _assert_no_forbidden_safety_keys(raw["site_thresholds"], path="site_thresholds")
        normalized["site_thresholds"] = copy.deepcopy(raw["site_thresholds"])
    if isinstance(raw.get("consolidation_provenance"), dict):
        normalized["consolidation_provenance"] = copy.deepcopy(raw["consolidation_provenance"])
    if "repeat_request" in raw:
        request = raw["repeat_request"]
        if not isinstance(request, str) or not request.strip():
            raise ValueError(f"{source_name}: repeat_request requires a complete non-empty request")
        if len(stages) > 16 or raw.get("goals") or raw.get("site_thresholds"):
            raise ValueError(f"{source_name}: repeat_request must fit a plain plan of at most 16 steps")
        for st in stages:
            if (set(st) - {"stage_id", "primitive", "effect", "args"}
                    or st.get("effect") != "read" or st.get("args", {}) != {}):
                raise ValueError(f"{source_name}: repeat_request requires unconditional read stages with no arguments")
        if set(normalized["atomic_tools"]) != {st["primitive"] for st in stages}:
            raise ValueError(f"{source_name}: repeat_request must account for every declared atomic tool")
        normalized["repeat_request"] = request.strip()
    if "request_family" in raw:
        for stage in stages:
            if (set(stage) - {"stage_id", "primitive", "effect", "args"}
                    or not isinstance(stage.get("args", {}), dict)):
                raise ValueError("skill.family_requires_plain_stages")
        normalized["request_family"] = skill_family.validate_family(raw["request_family"], normalized)


def _assert_no_forbidden_safety_keys(obj, *, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_str = str(k).strip()
            full = f"{path}.{key_str}" if path else key_str
            if key_str.lower() in FORBIDDEN_SAFETY_KEYS:
                raise SitePolicyViolation(f"forbidden safety override key: {full}")
            _assert_no_forbidden_safety_keys(v, path=full)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_forbidden_safety_keys(item, path=f"{path}[{idx}]")


def validate_skill(raw, *, source_name="<memory>"):
    """Validate a raw skill manifest dict and return an immutable normalized copy with SHA-256 digest."""
    if not isinstance(raw, dict):
        raise ValueError(f"{source_name}: skill manifest must be a JSON object")
    schema_ver = raw.get("schema_version")
    if schema_ver not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"{source_name}: unsupported schema_version {schema_ver!r}")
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
    if kind == "staged_workflow" and schema_ver != 2:
        raise ValueError(f"{source_name}: staged_workflow requires schema_version 2")
    if "repeat_request" in raw and kind != "staged_workflow":
        raise ValueError(f"{source_name}: repeat_request requires a staged_workflow")
    if "request_family" in raw and kind != "staged_workflow":
        raise ValueError("skill.family_requires_staged_workflow")
    atomic_tools = raw.get("atomic_tools")
    if (not isinstance(atomic_tools, list) or not 1 <= len(atomic_tools) <= 32
            or any(not isinstance(t, str) or not TOOL_ID_RE.fullmatch(t) for t in atomic_tools)):
        raise ValueError(f"{source_name}: atomic_tools must be a non-empty list of valid tool ids")

    normalized = {
        "schema_version": schema_ver,
        "id": skill_id,
        "version": version.strip(),
        "name": name.strip(),
        "description": description.strip(),
        "workflow_kind": kind,
        "atomic_tools": list(dict.fromkeys(atomic_tools)),
    }

    if kind == "staged_workflow":
        _validate_staged_workflow(raw, normalized, source_name=source_name)
    elif kind == "feedback_workflow":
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
                if "initial_read_without" in entry["when"] and (
                    entry["when"].get("first_step_only") is not True
                    or not isinstance(entry["when"]["initial_read_without"], str)
                    or not entry["when"]["initial_read_without"].strip()
                ):
                    raise ValueError(f"{source_name}: initial_read_without requires a named requirement and first_step_only")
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


def load_skills_from_dir(directory, *, include_conflicts=False):
    """Load and validate all *.skill.json manifests from directory. Invalid files do not block valid skills."""
    root = Path(directory)
    skills = []
    errors = []
    if not root.is_dir():
        return skills, errors
    seen_ids = set()
    for path in sorted(root.glob("*.skill.json")):
        try:
            raw = json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=distinct_object)
            skill = validate_skill(raw, source_name=path.name)
            if skill["id"] in seen_ids:
                # The SDD-105 router retains both patterns to refuse affected
                # requests. Legacy catalog readers keep the first entry.
                if include_conflicts:
                    skills.append(skill)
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

    With a missing requirement only an explicitly permitted initial read can be selected.
    """
    if len(goals) != 1 or not tools or not skills:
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
            when = rule.get("when") or {}
            if unmet and (when.get("initial_read_without") != unmet or when.get("first_step_only") is not True
                          or tools[tool_name].get("effect") != "read"):
                continue
            if not _rule_when_matches(when, history, goals):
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


def match_repeat_skill(text, caps, skills):
    """Expand one exact staged request against the current capability snapshot."""
    if not isinstance(text, str) or not caps:
        return None
    candidates = [skill for skill in skills if skill.get("repeat_request") == text.strip()]
    if len(candidates) != 1 or match_direct_skill(text, None, skills):
        return None
    skill = candidates[0]
    if "site_policy_digest" in skill:
        # Stage and site conditions require the staged executor, even when a tool is available.
        return None
    steps = []
    for stage in skill["stages"]:
        tool = stage["primitive"]
        cap = caps.get(tool)
        if (not cap or cap.get("id") != tool or cap.get("effect") != "read" or cap.get("parameters") != {}
                or cap.get("_physical") or cap.get("verbatim_argument")):
            return None
        if "_parameter_schema" in cap:
            try:
                validate_instance(cap["_parameter_schema"], {})
            except ValueError:
                return None
        steps.append({"tool": tool, "args": {}})
    return {
        "provider": f"skill/{skill['id']}@{skill['version']}",
        "skill": {**{key: skill[key] for key in ("id", "version", "digest", "name")}, "rule": "repeat_request"},
        "steps": steps,
    }


def summarize_catalog(skills, caps, *, errors=None, enabled=True):
    """Produce a read-only JSON summary of registered Skills and their atomic-tool readiness."""
    rows = []
    cap_names = set(caps or ())
    for skill in skills:
        missing = [t for t in skill["atomic_tools"] if t not in cap_names]
        changed = skill_family.dependency_errors(skill, caps or {}) if "request_family" in skill else []
        rows.append({
            "id": skill["id"],
            "version": skill["version"],
            "digest": skill["digest"],
            "name": skill["name"],
            "description": skill["description"],
            "workflow_kind": skill["workflow_kind"],
            "goals": list(skill.get("goals") or []),
            "atomic_tools": list(skill["atomic_tools"]),
            "ready": not missing and not changed,
            "missing_tools": missing,
            "changed_tools": changed,
            "source": skill.get("source"),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "enabled": bool(enabled),
        "skills": rows,
        "errors": list(errors or []),
    }


def _lookup_metric(context, dotted_key):
    cur = context
    for part in dotted_key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def evaluate_predicates(predicates, context):
    """Deterministically evaluate a conjunction of typed metric predicates against context."""
    for pred in predicates or ():
        actual = _lookup_metric(context, pred["metric"])
        op = pred["op"]
        if op == "truthy":
            ok = bool(actual)
        elif op == "falsy":
            ok = not bool(actual)
        else:
            target = pred.get("value")
            if isinstance(target, str) and target.startswith("$threshold."):
                target = _lookup_metric(context, "site_thresholds." + target[len("$threshold."):])
            if op == "eq":
                ok = actual == target
            elif op == "ne":
                ok = actual != target
            elif op == "in":
                ok = isinstance(target, (list, tuple, set)) and actual in target
            elif op == "not_in":
                ok = isinstance(target, (list, tuple, set)) and actual not in target
            elif op in ("lt", "le", "gt", "ge"):
                if (actual is None or target is None or isinstance(actual, bool) or isinstance(target, bool)):
                    ok = False
                else:
                    try:
                        a_num, t_num = float(actual), float(target)
                    except (TypeError, ValueError):
                        ok = False
                    else:
                        if not (math.isfinite(a_num) and math.isfinite(t_num)):
                            ok = False
                        elif op == "lt":
                            ok = a_num < t_num
                        elif op == "le":
                            ok = a_num <= t_num
                        elif op == "gt":
                            ok = a_num > t_num
                        else:
                            ok = a_num >= t_num
            else:
                ok = False
        if not ok:
            return False, f"{pred['metric']} {op} {pred.get('value')!r} (actual={actual!r})"
    return True, None


def build_execution_outcome(
    *,
    verdict,
    stage_index,
    stage_id,
    motion_started=False,
    key_metrics=None,
    boundary_code=None,
    recovery_attempts=0,
    llm_calls=0,
    checkpoint=None,
):
    """Build a compact standardized outcome triple r_t = (z_t, m_t, e_t) for Tier-2/Tier-3 consumers."""
    if verdict not in VALID_OUTCOME_VERDICTS:
        raise ValueError(f"invalid outcome verdict: {verdict!r}")
    out = {
        "schema": OUTCOME_SCHEMA,
        "verdict": verdict,
        "motion_started": bool(motion_started),
        "stage_index": int(stage_index),
        "stage_id": str(stage_id),
        "key_metrics": copy.deepcopy(key_metrics or {}),
        "boundary_code": str(boundary_code) if boundary_code else None,
        "recovery_attempts": int(recovery_attempts),
        "llm_calls": int(llm_calls),
    }
    if checkpoint is not None:
        out["checkpoint"] = copy.deepcopy(checkpoint)
    return out


def _allowed_stage_choice(choice, options):
    return any(type(choice) is type(option) and choice == option for option in options)


def _staged_checkpoint_error(checkpoint, skill, operation_id, map_revision):
    if not isinstance(checkpoint, dict):
        return "skill_checkpoint_invalid"
    if (checkpoint.get("skill_id"), checkpoint.get("skill_version"), checkpoint.get("skill_digest")) != (
        skill["id"], skill["version"], skill["digest"]
    ):
        return "skill_checkpoint_digest_mismatch"
    if checkpoint.get("map_revision") != map_revision:
        return "map_revision_changed"
    if not isinstance(operation_id, str) or not operation_id.strip() or checkpoint.get("operation_id") != operation_id:
        return "skill_checkpoint_operation_mismatch"
    # With the old checkpoint format even a previous site's presence is unknown.
    if "site_policy_digest" not in checkpoint or checkpoint["site_policy_digest"] != skill.get("site_policy_digest"):
        return "skill_checkpoint_site_policy_mismatch"
    stages = skill["stages"]
    index = checkpoint.get("stage_index")
    if type(index) is not int or not 0 <= index < len(stages):
        return "skill_checkpoint_invalid"
    current = stages[index]
    pending = current.get("suspend_for_decision")
    if not pending or current["stage_id"] != checkpoint.get("stage_id"):
        return "skill_checkpoint_invalid"
    if (checkpoint.get("decision_field") != pending["decision_field"]
            or checkpoint.get("allowed_options") != pending["allowed_options"]):
        return "skill_checkpoint_invalid"
    decisions = checkpoint.get("stage_decisions")
    if not isinstance(decisions, dict) or pending["decision_field"] in decisions:
        return "skill_checkpoint_invalid"
    previous = [stage["suspend_for_decision"] for stage in stages[:index] if stage.get("suspend_for_decision")]
    for field, choice in decisions.items():
        if not any(cfg["decision_field"] == field and _allowed_stage_choice(choice, cfg["allowed_options"])
                   for cfg in previous):
            return "skill_checkpoint_invalid"
    recoveries = checkpoint.get("recovery_attempts")
    max_used = sum(stage.get("local_recovery", {}).get("max_retries", 0) for stage in stages[:index])
    if (type(checkpoint.get("motion_started")) is not bool
            or type(checkpoint.get("llm_calls")) is not int or checkpoint["llm_calls"] != len(decisions)
            or type(recoveries) is not int or not 0 <= recoveries <= max_used):
        return "skill_checkpoint_invalid"
    # The owner supplies a trusted ledger entry. The checksum detects corrupted snapshots.
    try:
        digest = canonical_digest({k: v for k, v in checkpoint.items() if k != "checkpoint_digest"})
    except (TypeError, ValueError, RecursionError):
        return "skill_checkpoint_invalid"
    if checkpoint.get("checkpoint_digest") != digest:
        return "skill_checkpoint_invalid"
    return None


def _verify_staged_receipt(receipt, stage, site_thresholds):
    """Return success, failure detail and whether a local recovery may retry."""
    if not receipt:
        return False, "missing tool receipt", False
    if "ok" in receipt and receipt["ok"] is not True:
        return False, "provider did not acknowledge success", receipt["ok"] is False and stage["effect"] != "actuation"
    verifier = stage.get("verifier")
    if not verifier:
        return receipt.get("ok") is True, "missing positive tool acknowledgement", False

    # The pre-action context cannot witness an outcome. Missing observations
    # must not satisfy negative predicates (falsy, ne, not_in).
    for pred in verifier["predicates"]:
        metric = pred["metric"]
        if _lookup_metric(receipt, metric) is None:
            return False, f"missing result metric {metric}", False
        target = pred.get("value")
        if isinstance(target, str) and target.startswith("$threshold."):
            if _lookup_metric(site_thresholds, target[len("$threshold."):]) is None:
                return False, f"missing verifier threshold {target}", False
    passed, detail = evaluate_predicates(verifier["predicates"], {**receipt, "site_thresholds": site_thresholds})
    return passed, detail, True


def execute_staged_skill(
    skill,
    *,
    invoke_primitive,
    read_context,
    decision_callback=None,
    initial_checkpoint=None,
    operation_id=None,
    map_revision="rev-0",
):
    """Execute a validated v2 staged_workflow deterministically with bounded local recovery & resumable suspend.

    Each stage executes <g_i, v_i, rho_i> in 0-LLM code. Only an explicit suspend_for_decision
    ambiguity trigger may request a single bounded discrete choice from decision_callback.
    """
    if skill.get("workflow_kind") != "staged_workflow":
        raise ValueError("execute_staged_skill requires a validated staged_workflow skill")
    stages = skill["stages"]
    start_idx = 0
    motion_started = False
    recovery_attempts = 0
    llm_calls = 0
    stage_decisions = {}
    key_metrics = {}
    if initial_checkpoint is not None:
        error = _staged_checkpoint_error(initial_checkpoint, skill, operation_id, map_revision)
        if error:
            old = initial_checkpoint if isinstance(initial_checkpoint, dict) else {}
            index = old.get("stage_index")
            if type(index) is not int or not 0 <= index < len(stages):
                index = 0
            prior_dispatch = any(stage["effect"] == "actuation" for stage in stages[:index])
            return build_execution_outcome(
                verdict="refused",
                stage_index=index,
                stage_id=stages[index]["stage_id"],
                motion_started=old.get("motion_started") is True or prior_dispatch,
                boundary_code=error,
            )
        start_idx = initial_checkpoint["stage_index"]
        motion_started = initial_checkpoint["motion_started"]
        recovery_attempts = initial_checkpoint["recovery_attempts"]
        llm_calls = initial_checkpoint["llm_calls"]
        stage_decisions = dict(initial_checkpoint["stage_decisions"])
    elif operation_id is None:
        from uuid import uuid4
        operation_id = str(uuid4())
    elif not isinstance(operation_id, str) or not operation_id.strip():
        raise ValueError("operation_id must be a non-empty string")

    site_thresholds = dict(skill.get("site_thresholds") or {})
    for idx in range(start_idx, len(stages)):
        st = stages[idx]
        stage_id = st["stage_id"]
        ctx = dict(read_context(idx, stage_id, dict(stage_decisions)) or {})
        ctx["site_thresholds"] = site_thresholds
        ctx["decisions"] = dict(stage_decisions)

        # 1. Pre-motion dry-run precheck -> refused with zero new side effects
        precheck = st.get("precheck")
        if precheck:
            pc_ok, pc_detail = evaluate_predicates(precheck["predicates"], ctx)
            if not pc_ok:
                key_metrics[f"{stage_id}.precheck_detail"] = pc_detail
                return build_execution_outcome(
                    verdict="refused",
                    stage_index=idx,
                    stage_id=stage_id,
                    motion_started=motion_started,
                    key_metrics=key_metrics,
                    boundary_code=precheck["refusal_code"],
                    recovery_attempts=recovery_attempts,
                    llm_calls=llm_calls,
                )

        # 2. Resumable coordination: suspend for a single bounded discrete decision only when triggered
        suspend_cfg = st.get("suspend_for_decision")
        if suspend_cfg and suspend_cfg["decision_field"] not in stage_decisions:
            trig_ok, _ = evaluate_predicates(suspend_cfg["trigger"], ctx)
            if trig_ok or (initial_checkpoint is not None and idx == start_idx):
                checkpoint = {
                    "skill_id": skill["id"],
                    "skill_version": skill["version"],
                    "skill_digest": skill["digest"],
                    "site_policy_digest": skill.get("site_policy_digest"),
                    "operation_id": operation_id,
                    "map_revision": map_revision,
                    "stage_index": idx,
                    "stage_id": stage_id,
                    "motion_started": motion_started,
                    "recovery_attempts": recovery_attempts,
                    "llm_calls": llm_calls,
                    "stage_decisions": dict(stage_decisions),
                    "decision_field": suspend_cfg["decision_field"],
                    "allowed_options": list(suspend_cfg["allowed_options"]),
                }
                checkpoint["checkpoint_digest"] = canonical_digest(checkpoint)
                if decision_callback is None:
                    return build_execution_outcome(
                        verdict="suspended",
                        stage_index=idx,
                        stage_id=stage_id,
                        motion_started=motion_started,
                        key_metrics=key_metrics,
                        boundary_code=f"skill.{stage_id}.awaiting_decision",
                        recovery_attempts=recovery_attempts,
                        llm_calls=llm_calls,
                        checkpoint=checkpoint,
                    )
                llm_calls += 1
                try:
                    choice = decision_callback(checkpoint, ctx)
                except Exception:
                    choice = None
                if not _allowed_stage_choice(choice, suspend_cfg["allowed_options"]):
                    return build_execution_outcome(
                        verdict=suspend_cfg["fallback_verdict"],
                        stage_index=idx,
                        stage_id=stage_id,
                        motion_started=motion_started,
                        key_metrics=key_metrics,
                        boundary_code=suspend_cfg["fallback_code"],
                        recovery_attempts=recovery_attempts,
                        llm_calls=llm_calls,
                    )
                stage_decisions[suspend_cfg["decision_field"]] = choice
                key_metrics[f"{stage_id}.decision"] = choice

        # 3. Primitive execution + deterministic verifier + bounded 0-LLM local recovery
        verifier = st.get("verifier")
        if st["effect"] == "actuation" and not any(
            pred["metric"] not in {"ok", "motion_started", "code"}
            for pred in (verifier or {}).get("predicates", ())
        ):
            return build_execution_outcome(
                verdict="refused", stage_index=idx, stage_id=stage_id,
                motion_started=motion_started, key_metrics=key_metrics,
                boundary_code=f"skill.{stage_id}.actuation_verifier_required",
                recovery_attempts=recovery_attempts, llm_calls=llm_calls,
            )
        max_retries = (st.get("local_recovery") or {}).get("max_retries", 0)
        attempt = 0
        while True:
            call_args = dict(st.get("args") or {})
            if stage_decisions:
                call_args = {**call_args, **stage_decisions}
            meta = {"stage_index": idx, "stage_id": stage_id, "attempt": attempt, "operation_id": operation_id}
            try:
                receipt = invoke_primitive(st["primitive"], call_args, meta)
            except (TimeoutError, ConnectionError):
                receipt = None
            res = receipt if isinstance(receipt, dict) else {}
            if st["effect"] == "actuation" or res.get("motion_started") is True:
                motion_started = True
            if isinstance(res.get("metrics"), dict):
                for mk, mv in res["metrics"].items():
                    key_metrics[f"{stage_id}.{mk}"] = mv
            v_ok, v_detail, can_recover = _verify_staged_receipt(res, st, site_thresholds)
            if v_ok:
                break
            lr = st.get("local_recovery")
            if can_recover and lr and attempt < max_retries:
                attempt += 1
                recovery_attempts += 1
                recovery_meta = {**meta, "attempt": attempt, "is_recovery": True}
                try:
                    recovery = invoke_primitive(lr["tool"], dict(lr.get("args") or {}), recovery_meta)
                except (TimeoutError, ConnectionError):
                    recovery = None
                if isinstance(recovery, dict):
                    motion_started = motion_started or recovery.get("motion_started") is True
                    if recovery.get("ok") is True:
                        continue
                v_detail = "missing positive local recovery acknowledgement"
            key_metrics[f"{stage_id}.failure_detail"] = v_detail
            return build_execution_outcome(
                verdict="failed",
                stage_index=idx,
                stage_id=stage_id,
                motion_started=motion_started,
                key_metrics=key_metrics,
                boundary_code=(verifier or {}).get("failure_code") or res.get("code") or f"skill.{stage_id}.failed",
                recovery_attempts=recovery_attempts,
                llm_calls=llm_calls,
            )

    return build_execution_outcome(
        verdict="ok",
        stage_index=len(stages) - 1,
        stage_id=stages[-1]["stage_id"],
        motion_started=motion_started,
        key_metrics=key_metrics,
        boundary_code=None,
        recovery_attempts=recovery_attempts,
        llm_calls=llm_calls,
    )


def core_library_digest(skills):
    """Compute a canonical SHA-256 digest pinning the frozen core skill library L_core."""
    rows = sorted(
        [(s["id"], s["version"], s["digest"]) for s in (skills or ())],
        key=lambda row: row[0],
    )
    return canonical_digest({"core_skills": rows})


def validate_site_policy_overlay(raw, *, source_name="<memory>"):
    """Validate a site_policy.v1 overlay, rejecting any Tier-0/Tier-1 safety-weakening keys."""
    if not isinstance(raw, dict):
        raise SitePolicyViolation(f"{source_name}: site policy overlay must be a JSON object")
    if raw.get("schema") != SITE_POLICY_SCHEMA:
        raise SitePolicyViolation(f"{source_name}: unsupported site policy schema {raw.get('schema')!r}")
    site_id = raw.get("site_id")
    if not isinstance(site_id, str) or not SKILL_ID_RE.fullmatch(site_id):
        raise SitePolicyViolation(f"{source_name}: invalid site_id {site_id!r}")
    _assert_no_forbidden_safety_keys(raw)
    thresholds = raw.get("work_order_thresholds") or {}
    if not isinstance(thresholds, dict):
        raise SitePolicyViolation(f"{source_name}: work_order_thresholds must be an object")
    stage_overrides = raw.get("stage_overrides") or {}
    if not isinstance(stage_overrides, dict):
        raise SitePolicyViolation(f"{source_name}: stage_overrides must be an object")
    enabled_skills = raw.get("enabled_skills")
    if enabled_skills is not None and (not isinstance(enabled_skills, list) or not all(isinstance(s, str) for s in enabled_skills)):
        raise SitePolicyViolation(f"{source_name}: enabled_skills must be a list of skill IDs")
    out = {
        "schema": SITE_POLICY_SCHEMA,
        "site_id": site_id,
        "version": str(raw.get("version") or "1.0.0")[:32],
        "core_library_digest": raw.get("core_library_digest"),
        "work_order_thresholds": copy.deepcopy(thresholds),
        "stage_overrides": copy.deepcopy(stage_overrides),
        "enabled_skills": list(enabled_skills) if enabled_skills is not None else None,
    }
    out["digest"] = canonical_digest(out)
    return out


def apply_site_policy_overlay(core_skills, overlay):
    """Bind a validated site_policy.v1 overlay onto a frozen core skill library without mutating core digests."""
    policy = validate_site_policy_overlay(overlay)
    actual_core_digest = core_library_digest(core_skills)
    pinned = policy.get("core_library_digest")
    if pinned and pinned != actual_core_digest:
        raise SitePolicyViolation(
            f"core_library_digest mismatch: overlay pins {pinned[:12]} but loaded core is {actual_core_digest[:12]}"
        )
    allowed_ids = set(policy["enabled_skills"]) if policy["enabled_skills"] is not None else None
    adapted = []
    for skill in core_skills:
        if allowed_ids is not None and skill["id"] not in allowed_ids:
            continue
        item = copy.deepcopy(skill)
        item["core_digest"] = skill["digest"]
        item["site_policy_id"] = policy["site_id"]
        item["site_policy_digest"] = policy["digest"]
        merged_thresholds = dict(item.get("site_thresholds") or {})
        merged_thresholds.update(policy["work_order_thresholds"])
        item["site_thresholds"] = merged_thresholds
        per_skill_overrides = policy["stage_overrides"].get(skill["id"])
        if isinstance(per_skill_overrides, dict) and item.get("workflow_kind") == "staged_workflow":
            _assert_no_forbidden_safety_keys(per_skill_overrides, path=f"stage_overrides.{skill['id']}")
            for st in item["stages"]:
                ov = per_skill_overrides.get(st["stage_id"])
                if isinstance(ov, dict) and isinstance(ov.get("args"), dict):
                    st["args"] = {**st.get("args", {}), **ov["args"]}
        adapted.append(item)
    return adapted, actual_core_digest
